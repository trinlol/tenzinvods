/* ==========================================================================
   tenzinvods.com — Minimal Cinema-Grey VOD Archive Frontend
   ========================================================================== */

(function () {
  'use strict';

  const state = {
    catalog: null,
    vods: [],
    filteredVods: [],
    activeVodId: null,
    activePartIndex: 0,
    viewMode: 'grid',
    search: '',
    monthFilter: null,
    category: '',
    statusFilter: 'all',
    sort: 'newest',
    youtubePlaylists: [],
    ytSectionInView: false,
    chatMode: (() => {
      try {
        const saved = localStorage.getItem('vods_chat_mode');
        if (saved === 'side' || saved === 'off') return saved;
      } catch (_) {}
      return 'side';
    })(),
    chatComments: null,
    chatVodId: null,
    chatPartStartSec: 0,
    chatDisplayOffsetSec: 0,
    chatLastIdx: -2,
    liveData: null,
    isWatchingLive: false,
    activeLiveChannel: null,
    userSelectedVod: false,
    isAdmin: false,
    videoSource: (document.body && document.body.dataset && document.body.dataset.playbackSource) || 'auto',
  };

  const chatCache = new Map();
  const thirdPartyEmotes = new Map();
  const twitchBadges = new Map();
  let ytApiPromise = null;
  let ytPlayer = null;
  let ytPlayerReady = false;
  let hlsPlayer = null;
  let activeVideoEl = null;
  let skipToastTimer = null;
  let chatPollTimer = null;
  let liveVolumePollTimer = null;
  let liveTwitchPlayer = null;
  let chatRenderNonce = 0;
  let liveChatWs = null;
  let liveChatReconnectTimer = null;

  const CHAT_FALLBACK_COLORS = [
    '#FF6B6B', '#4ECDC4', '#FFD166', '#9B89FF',
    '#F78C6B', '#66D9EF', '#A6E22E', '#FF85C0',
    '#56CFE1', '#FFB703', '#C77DFF', '#80ED99',
  ];

  const el = {
    body: document.body,
    homeLink: document.getElementById('home-link'),
    statVodCount: document.getElementById('stat-vod-count'),
    statPartCount: document.getElementById('stat-part-count'),
    statTotalDuration: document.getElementById('stat-total-duration'),
    statUpdated: document.getElementById('stat-updated'),

    deckSection: document.getElementById('deck-section'),
    theaterStage: document.getElementById('theater-stage'),
    chatSidebar: document.getElementById('chat-sidebar'),
    chatSidebarList: document.getElementById('chat-sidebar-list'),
    chatSidebarMeta: document.getElementById('chat-sidebar-meta'),
    copyLinkBtn: document.getElementById('copy-link-btn'),
    copyTimestampBtn: document.getElementById('copy-timestamp-btn'),
    chatToggleBtn: document.getElementById('chat-toggle-btn'),
    monitorReelIndicator: document.getElementById('monitor-reel-indicator'),
    monitorViewport: document.getElementById('monitor-viewport'),

    tapeSelectorPanel: document.getElementById('tape-selector-panel'),
    tapeSelectorGrid: document.getElementById('tape-selector-grid'),

    deckTitle: document.getElementById('deck-title'),
    deckLinks: document.getElementById('deck-links'),
    deckDate: document.getElementById('deck-date'),
    deckGame: document.getElementById('deck-game'),
    deckDuration: document.getElementById('deck-duration'),

    viewGridBtn: document.getElementById('view-grid-btn'),
    viewTableBtn: document.getElementById('view-table-btn'),
    searchInput: document.getElementById('search-input'),
    ytPlaylistsPanel: document.getElementById('yt-playlists-panel'),
    ytPlaylistsList: document.getElementById('yt-playlists-list'),
    monthFilter: document.getElementById('month-filter'),
    categoryFilter: document.getElementById('category-filter'),
    statusFilter: document.getElementById('status-filter'),
    sortSelect: document.getElementById('sort-select'),

    catalogState: document.getElementById('catalog-state'),
    catalogGrid: document.getElementById('catalog-grid'),
    catalogTableWrap: document.getElementById('catalog-table-wrap'),
    catalogTableBody: document.getElementById('catalog-table-body'),
  };

  /* ------------------------------------------------------------------------
     Formatting & Helpers
     ------------------------------------------------------------------------ */

  function formatTimecode(totalSeconds) {
    const secs = Math.max(0, Math.floor(Number(totalSeconds) || 0));
    const h = Math.floor(secs / 3600);
    const m = Math.floor((secs % 3600) / 60);
    const s = secs % 60;
    if (h > 0) {
      return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function formatFileSize(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return '';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let unit = 0;
    let value = n;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit += 1;
    }
    return unit === 0 ? `${Math.round(value)} ${units[unit]}` : `${value.toFixed(1)} ${units[unit]}`;
  }

  function formatDateISO(isoStr) {
    if (!isoStr) return '';
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 10);
    return d.toISOString().slice(0, 10);
  }

  function isUSVisitor() {
    return ((el.body && el.body.dataset && el.body.dataset.country) || 'GB').toUpperCase() === 'US';
  }

  function formatDateShort(isoStr) {
    if (!isoStr) return 'Unknown date';
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 10);
    const dd = String(d.getDate()).padStart(2, '0');
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const yyyy = d.getFullYear();
    return isUSVisitor() ? `${mm}/${dd}/${yyyy}` : `${dd}/${mm}/${yyyy}`;
  }

  function escapeHtml(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getParts(vod) {
    if (!vod || !Array.isArray(vod.parts)) return [];
    return vod.parts.slice().sort((a, b) => (a.part_index || 0) - (b.part_index || 0));
  }

  // Site-timeline range for a YouTube part. The site plays the whole VOD as
  // one HLS video (intro included), while the YouTube parts have the intro
  // cut out: Part 1 therefore starts at the Skip Intro point on the site
  // timeline, and the last part runs to the end of the video. Middle parts
  // use their stored boundaries as-is.
  function getPartSiteRange(vod, part, idx, parts) {
    const introEndSec = Number(vod && vod.intro_end_sec) || 0;
    let startSec = Number(part && part.start_sec) || 0;
    let endSec = Number(part && part.end_sec) || 0;
    if (!endSec && part) {
      endSec = startSec + (Number(part.duration_sec) || 0);
    }
    if (idx === 0 && introEndSec > 5 && startSec < introEndSec) {
      startSec = introEndSec;
    }
    const isLast = Array.isArray(parts) && parts.length > 0 && idx >= parts.length - 1;
    if (isLast) {
      const dur = Number(vod && vod.duration_sec) || 0;
      if (dur > endSec) endSec = dur;
    }
    if (endSec < startSec) endSec = startSec;
    return { startSec, endSec };
  }

  function getVodAvailability(vod) {
    const parts = getParts(vod);
    if (parts.length === 0) {
      return { kind: 'queued', label: 'Processing', readyCount: 0, pendingCount: 1 };
    }
    const readyCount = parts.filter((p) => p.state === 'ready' && p.youtube_id).length;
    const pendingCount = parts.length - readyCount;

    if (readyCount === parts.length) {
      return { kind: 'ready', label: 'Ready', readyCount, pendingCount: 0 };
    }
    if (readyCount > 0) {
      return { kind: 'vault', label: `${readyCount}/${parts.length} Ready`, readyCount, pendingCount };
    }
    if (parts.some((p) => p.state === 'private_pending')) {
      return { kind: 'vault', label: 'Pending Unlisted', readyCount, pendingCount };
    }
    return { kind: 'queued', label: 'Uploading', readyCount, pendingCount };
  }

  function parseInitialRoute() {
    const dataVod = (el.body.dataset.initialVod || '').trim();
    const pathMatch = window.location.pathname.match(/^\/vod\/([^/]+)\/?$/);
    const vodId = dataVod || (pathMatch ? decodeURIComponent(pathMatch[1]) : null);
    const params = new URLSearchParams(window.location.search);
    const partParam = parseInt(params.get('part') || '1', 10);
    const partIndex = Number.isFinite(partParam) && partParam >= 1 ? partParam - 1 : 0;
    const tParam = parseFloat(params.get('t') || '');
    const timestampSec = Number.isFinite(tParam) && tParam >= 0 ? tParam : null;
    return { vodId, partIndex, timestampSec };
  }

  function syncUrl(vod, partIndex, replace) {
    if (!vod) return;
    const basePath = `/vod/${encodeURIComponent(vod.vod_id)}`;
    const nextUrl = basePath;
    if (window.location.pathname + window.location.search !== nextUrl) {
      const fn = replace ? window.history.replaceState : window.history.pushState;
      fn.call(window.history, { vodId: vod.vod_id, partIndex: 0 }, '', nextUrl);
    }
    const siteTitle = (state.catalog && state.catalog.site && state.catalog.site.title) || 'VOD Archive';
    document.title = vod.title ? `${vod.title} - ${siteTitle}` : siteTitle;
  }

  /* ------------------------------------------------------------------------
     Stats & Filters
     ------------------------------------------------------------------------ */

  function renderStats() {
    const vods = state.vods;
    const totalSec = vods.reduce((acc, v) => acc + (Number(v.duration_sec) || 0), 0);
    const totalHours = Math.round(totalSec / 3600);

    if (el.statVodCount) el.statVodCount.textContent = `${vods.length} ${vods.length === 1 ? 'stream' : 'streams'}`;
    if (el.statTotalDuration) el.statTotalDuration.textContent = totalHours > 0 ? `${totalHours}h archived` : formatTimecode(totalSec);
  }

  function formatChapterTs(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function getVodSiteChapters(vod) {
    const raw = Array.isArray(vod && vod.chapters) ? vod.chapters : [];
    if (!raw.length) return [];
    const offset = Number(vod && vod.chat_offset_sec) || 0;
    const cleaned = [];
    raw.forEach((ch) => {
      if (!ch || typeof ch !== 'object') return;
      const title = String(ch.title || '').trim();
      if (!title) return;
      const startSec = Math.max(0, (Number(ch.start_sec) || 0) - offset);
      const endSec = Math.max(startSec, (Number(ch.end_sec) || startSec) - offset);
      cleaned.push({ startSec, endSec, title });
    });
    if (!cleaned.length) return [];
    cleaned.sort((a, b) => a.startSec - b.startSec);

    const merged = [{ ...cleaned[0] }];
    for (let i = 1; i < cleaned.length; i += 1) {
      const cur = cleaned[i];
      const prev = merged[merged.length - 1];
      if (cur.title.toLowerCase() === prev.title.toLowerCase()) {
        prev.endSec = Math.max(prev.endSec, cur.endSec);
      } else {
        merged.push({ ...cur });
      }
    }
    const filtered =
      merged.length > 1
        ? merged.filter((ch) => ch.endSec - ch.startSec >= 10 || ch.endSec === ch.startSec)
        : merged;
    const out = filtered.length ? filtered : merged;
    out[0].startSec = 0;
    return out;
  }

  function shouldUseHls(vod) {
    if (!vod || !vod.hls_url) return false;
    return state.videoSource !== 'youtube';
  }

  function resolveVodChapterTarget(vod, rawStartSec) {
    const raw = Math.max(0, Number(rawStartSec) || 0);
    const parts = getParts(vod);
    if (shouldUseHls(vod) || !parts.length) {
      return {
        partIdx: 0,
        partCount: parts.length || 1,
        localSec: raw,
        displaySec: raw,
        seekSec: raw,
      };
    }

    let pIdx = parts.findIndex((p) => {
      const ps = Number(p.start_sec) || 0;
      const pe = Number(p.end_sec) || 0;
      return raw >= ps && (pe <= ps || raw < pe);
    });
    if (pIdx < 0) {
      pIdx = raw < (Number(parts[0].start_sec) || 0) ? 0 : parts.length - 1;
    }

    const targetPart = parts[pIdx];
    const pStart = Number(targetPart && targetPart.start_sec) || 0;
    const localSec = Math.max(0, raw - pStart);

    let cumulativeBefore = 0;
    for (let i = 0; i < pIdx; i += 1) {
      const s = Number(parts[i].start_sec) || 0;
      const e = Number(parts[i].end_sec) || s;
      cumulativeBefore += Math.max(0, e - s);
    }
    return {
      partIdx: pIdx,
      partCount: parts.length,
      localSec,
      displaySec: cumulativeBefore + localSec,
      seekSec: pStart + localSec,
    };
  }

  function jumpToVodTimestamp(vodId, targetSec) {
    const sec = Math.max(0, Number(targetSec) || 0);
    if (!state.isWatchingLive && String(state.activeVodId) === String(vodId) && activeVideoEl) {
      try {
        activeVideoEl.currentTime = sec;
        const p = activeVideoEl.play();
        if (p && typeof p.catch === 'function') p.catch(() => {});
      } catch (_) {}
      renderChatAtTime(state.chatPartStartSec + sec);
      flushActiveVodProgress();
      if (el.deckSection) {
        el.deckSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      return;
    }

    const vodNow = state.vods.find((v) => String(v.vod_id) === String(vodId));
    const resolved = vodNow ? resolveVodChapterTarget(vodNow, sec) : null;

    if (
      !state.isWatchingLive &&
      String(state.activeVodId) === String(vodId) &&
      resolved &&
      resolved.partIdx === state.activePartIndex &&
      ytPlayer &&
      ytPlayerReady &&
      typeof ytPlayer.seekTo === 'function'
    ) {
      let playerState = -1;
      try {
        if (typeof ytPlayer.getPlayerState === 'function') {
          playerState = Number(ytPlayer.getPlayerState());
        }
      } catch (_) {}
      // Only seek in-place when the YouTube player has already started (1=playing, 2=paused, 3=buffering).
      // If still unstarted (-1) or cued (5), reload the iframe with ?start=<sec>&autoplay=1 below.
      if (playerState === 1 || playerState === 2 || playerState === 3) {
        try {
          ytPlayer.seekTo(resolved.localSec, true);
          if (typeof ytPlayer.playVideo === 'function') ytPlayer.playVideo();
        } catch (_) {}
        renderChatAtTime(state.chatPartStartSec + resolved.localSec);
        flushActiveVodProgress();
        if (el.deckSection) {
          el.deckSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        return;
      }
    }

    selectVod(vodId, resolved ? resolved.partIdx : 0, {
      scrollToDeck: true,
      userInitiated: true,
      explicitPart: true,
      timestampSec: resolved ? resolved.seekSec : sec,
    });
  }

  function populateCategoryFilter() {
    const catSet = new Set();
    state.vods.forEach((v) => {
      if (v && v.game && v.game.trim()) catSet.add(v.game.trim());
      getVodSiteChapters(v).forEach((ch) => {
        if (ch.title) catSet.add(ch.title);
      });
    });
    const categories = Array.from(catSet).sort((a, b) => a.localeCompare(b));

    const current = el.categoryFilter.value;
    el.categoryFilter.innerHTML = '<option value="">All Categories</option>';
    categories.forEach((cat) => {
      const opt = document.createElement('option');
      opt.value = cat;
      opt.textContent = cat;
      el.categoryFilter.appendChild(opt);
    });
    if (categories.includes(current)) {
      el.categoryFilter.value = current;
    }
  }

  const MONTH_NAMES = [
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December',
  ];

  function getVodMonthKey(vod) {
    if (!vod || !vod.uploaded_at) return '';
    const d = new Date(vod.uploaded_at);
    if (Number.isNaN(d.getTime())) return '';
    return d.toISOString().slice(0, 7);
  }

  function getAvailableMonthKeys() {
    return Array.from(new Set(state.vods.map(getVodMonthKey).filter(Boolean)))
      .sort()
      .reverse();
  }

  function formatMonthLabel(monthKey) {
    const parts = String(monthKey || '').split('-');
    const year = parts[0] || '';
    const monthName = MONTH_NAMES[(Number(parts[1]) || 0) - 1];
    return monthName && year ? `${monthName} ${year}` : String(monthKey || '');
  }

  function defaultMonthKey() {
    const currentKey = new Date().toISOString().slice(0, 7);
    return getAvailableMonthKeys().includes(currentKey) ? currentKey : '';
  }

  function populateMonthFilter() {
    if (!el.monthFilter) return;
    const months = getAvailableMonthKeys();

    // state.monthFilter === null means "not chosen yet": default to the
    // current month. Once the user picks (including All Months), preserve
    // that choice across catalog reloads.
    let desired = state.monthFilter;
    if (desired === null || desired === undefined) {
      desired = defaultMonthKey();
    } else if (desired && !months.includes(desired)) {
      desired = '';
    }

    el.monthFilter.innerHTML = '<option value="">All Months</option>';
    months.forEach((monthKey) => {
      const opt = document.createElement('option');
      opt.value = monthKey;
      opt.textContent = formatMonthLabel(monthKey);
      el.monthFilter.appendChild(opt);
    });

    state.monthFilter = desired;
    el.monthFilter.value = desired;
  }

  async function loadYouTubePlaylists() {
    try {
      const resp = await fetch('/api/youtube-playlists', {
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const list = Array.isArray(data && data.playlists) ? data.playlists : [];
      state.youtubePlaylists = list
        .filter((p) => p && p.url)
        .slice(0, 12);
    } catch (_) {
      state.youtubePlaylists = [];
    }
    renderYouTubePlaylistsPanel();
  }

  function updateYouTubePlaylistsPanelVisibility() {
    const section = document.querySelector('.catalog-section');
    if (!section) return;
    const rect = section.getBoundingClientRect();
    const next = rect.top <= window.innerHeight * 0.6 && rect.bottom > 0;
    if (next !== state.ytSectionInView) {
      state.ytSectionInView = next;
      renderYouTubePlaylistsPanel();
    }
  }

  function renderYouTubePlaylistsPanel() {
    if (!el.ytPlaylistsPanel || !el.ytPlaylistsList) return;
    const items = state.youtubePlaylists || [];
    if (!items.length) {
      el.ytPlaylistsPanel.hidden = true;
      el.ytPlaylistsPanel.classList.remove('is-in-view');
      el.ytPlaylistsList.innerHTML = '';
      return;
    }
    el.ytPlaylistsPanel.hidden = false;
    el.ytPlaylistsPanel.classList.toggle('is-in-view', Boolean(state.ytSectionInView));
    el.ytPlaylistsList.innerHTML = items
      .map(
        (p) =>
          `<a class="yt-playlist-btn" href="${escapeHtml(p.url)}" target="_blank" rel="noopener noreferrer"><span>${escapeHtml(formatMonthLabel(p.month) || p.title)}</span><span aria-hidden="true">↗</span></a>`
      )
      .join('');
  }

  function applyFiltersAndRender() {
    const q = state.search.trim().toLowerCase();
    const month = state.monthFilter || '';
    const cat = state.category;
    const status = state.statusFilter;

    let list = state.vods.filter((vod) => {
      if (month && getVodMonthKey(vod) !== month) return false;

      if (cat) {
        const vodCats = getVodSiteChapters(vod).map((c) => c.title);
        if ((vod.game || '') !== cat && !vodCats.includes(cat)) return false;
      }

      if (status !== 'all') {
        const avail = getVodAvailability(vod);
        if (status === 'ready' && avail.readyCount === 0) return false;
        if (status === 'vault' && avail.pendingCount === 0) return false;
      }

      if (q) {
        const haystack = [
          vod.title || '',
          vod.game || '',
          ...getVodSiteChapters(vod).map((c) => c.title),
          vod.vod_id || '',
          formatDateISO(vod.uploaded_at),
          formatDateShort(vod.uploaded_at),
        ]
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });

    if (state.sort === 'oldest') {
      list = list.slice().sort((a, b) => String(a.uploaded_at || '').localeCompare(String(b.uploaded_at || '')));
    } else if (state.sort === 'longest') {
      list = list.slice().sort((a, b) => (Number(b.duration_sec) || 0) - (Number(a.duration_sec) || 0));
    } else {
      list = list.slice().sort((a, b) => String(b.uploaded_at || '').localeCompare(String(a.uploaded_at || '')));
    }

    state.filteredVods = list;
    renderCatalogViews();
  }

  /* ------------------------------------------------------------------------
     Active Player Rendering
     ------------------------------------------------------------------------ */

  function selectVod(vodId, partIndex, opts) {
    const options = opts || {};
    const vod = state.vods.find((v) => String(v.vod_id) === String(vodId));
    if (!vod) return;

    const parts = getParts(vod);
    let requestedIndex = partIndex;
    if (!options.explicitPart && (!Number.isFinite(requestedIndex) || requestedIndex === 0) && !shouldUseHls(vod)) {
      const saved = getSavedPlayback(vod.vod_id);
      if (saved && Number.isFinite(saved.part) && saved.part > 0 && saved.part < parts.length) {
        requestedIndex = saved.part;
      }
    }
    // Shared ?t= timestamp links: for YouTube-part playback, pick the
    // part containing the moment (HLS uses the timestamp directly).
    if (Number.isFinite(options.timestampSec) && !shouldUseHls(vod) && parts.length) {
      const tSec = options.timestampSec;
      let tsIndex = parts.findIndex(
        (p) => tSec >= (Number(p.start_sec) || 0) && tSec < (Number(p.end_sec) || 0)
      );
      if (tsIndex < 0) {
        tsIndex = tSec < (Number(parts[0].start_sec) || 0) ? 0 : parts.length - 1;
      }
      requestedIndex = tsIndex;
    }
    let safeIndex = Number.isFinite(requestedIndex) ? requestedIndex : 0;
    if (safeIndex < 0 || safeIndex >= parts.length) {
      safeIndex = 0;
    }

    state.isWatchingLive = false;
    state.activeLiveChannel = null;
    if (el.theaterStage) el.theaterStage.classList.remove('is-live-stream');
    disconnectLiveChatWs();
    if (options.userInitiated) {
      state.userSelectedVod = true;
    }
    if (el.chatSidebar) {
      el.chatSidebar.classList.remove('is-live-chat');
    }
    if (el.chatSidebarList) {
      el.chatSidebarList.classList.remove('is-live-embed');
    }

    state.activeVodId = vod.vod_id;
    state.activePartIndex = safeIndex;

    renderDeck(vod, safeIndex, options);
    renderCatalogViews();

    if (!options.skipUrlSync) {
      syncUrl(vod, safeIndex, Boolean(options.replaceUrl));
    }
    if (options.scrollToDeck) {
      el.deckSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function renderDeck(vod, partIndex, opts) {
    el.deckSection.hidden = false;
    if (el.copyTimestampBtn) el.copyTimestampBtn.hidden = false;

    const parts = getParts(vod);
    const isMultiPart = parts.length > 1;
    const activePart = parts[partIndex] || null;

    el.deckTitle.textContent = vod.title || `Stream ${vod.vod_id}`;
    el.deckDate.textContent = formatDateShort(vod.uploaded_at);
    el.deckGame.textContent = vod.game || 'Stream';
    el.deckDuration.textContent = formatTimecode(vod.duration_sec);

    const vodSizePill = document.getElementById('vod-size-pill');
    if (vodSizePill) {
      vodSizePill.hidden = true;
    }

    const vodDeckChapters = document.getElementById('vod-deck-chapters');
    if (vodDeckChapters) {
      const chaps = getVodSiteChapters(vod);
      if (chaps.length > 1) {
        el.deckGame.hidden = true;
        vodDeckChapters.hidden = false;
        vodDeckChapters.innerHTML = chaps
          .map((ch) => {
            const label = String(ch.title || 'Stream');
            const target = resolveVodChapterTarget(vod, ch.startSec);
            const dispTs = formatChapterTs(target.displaySec);
            const tip =
              !shouldUseHls(vod) && target.partCount > 1
                ? `Jump to ${label} (Part ${target.partIdx + 1} at ${formatChapterTs(target.localSec)})`
                : `Jump to ${label} (${dispTs})`;
            return `<button type="button" class="vod-chapter-chip" data-deck-seek="${target.seekSec}" title="${escapeHtml(tip)}"><span class="vod-chapter-chip-name">${escapeHtml(label)}</span><span class="vod-chapter-chip-ts">${dispTs}</span></button>`;
          })
          .join('');
        vodDeckChapters.querySelectorAll('[data-deck-seek]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const targetSec = parseFloat(btn.getAttribute('data-deck-seek') || '0') || 0;
            jumpToVodTimestamp(vod.vod_id, targetSec);
          });
        });
      } else {
        el.deckGame.hidden = false;
        vodDeckChapters.hidden = true;
        vodDeckChapters.innerHTML = '';
      }
    }

    const hasHls = Boolean(vod.hls_url);
    const hasReadyYt = parts.some((p) => p.state === 'ready' && p.youtube_id);
    const useHls = shouldUseHls(vod);

    if (isMultiPart && activePart && !useHls) {
      el.monitorReelIndicator.hidden = false;
      el.monitorReelIndicator.textContent = `Part ${partIndex + 1} of ${parts.length}`;
    } else {
      el.monitorReelIndicator.hidden = true;
      el.monitorReelIndicator.textContent = '';
    }

    renderMonitorViewport(vod, activePart, partIndex, isMultiPart, useHls, opts || {});

    if (isMultiPart && !useHls) {
      el.tapeSelectorPanel.hidden = false;
      el.tapeSelectorGrid.innerHTML = '';

      let cumStart = 0;
      parts.forEach((part, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `part-btn${idx === partIndex ? ' is-active' : ''}`;
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', idx === partIndex ? 'true' : 'false');

        const pStart = Number(part && part.start_sec) || 0;
        const pEnd = Math.max(pStart, Number(part && part.end_sec) || pStart);
        const partDur = Math.max(0, pEnd - pStart);
        const startTc = formatTimecode(cumStart);
        const endTc = formatTimecode(cumStart + partDur);
        cumStart += partDur;

        btn.innerHTML = `
          <span>Part ${idx + 1}</span>
          <span class="part-btn-time">${startTc}–${endTc}</span>
        `;

        btn.addEventListener('click', () => {
          selectVod(vod.vod_id, idx, { replaceUrl: false, explicitPart: true, userInitiated: true });
        });

        el.tapeSelectorGrid.appendChild(btn);
      });
    } else {
      el.tapeSelectorPanel.hidden = true;
      el.tapeSelectorGrid.innerHTML = '';
    }

    const linksHtml = [];
    if (activePart && activePart.state === 'ready' && activePart.youtube_id) {
      const ytUrl = activePart.youtube_url || `https://www.youtube.com/watch?v=${encodeURIComponent(activePart.youtube_id)}`;
      linksHtml.push(
        `<a class="btn-subtle" href="${escapeHtml(ytUrl)}" target="_blank" rel="noopener noreferrer">YouTube &nearr;</a>`
      );
    }
    if (vod.twitch_url) {
      linksHtml.push(
        `<a class="btn-subtle" href="${escapeHtml(vod.twitch_url)}" target="_blank" rel="noopener noreferrer">Twitch &nearr;</a>`
      );
    }
    if (useHls && vod.hls_url) {
      linksHtml.push(
        `<button type="button" class="vod-dl-cta js-open-vod-dl" data-vod-id="${escapeHtml(vod.vod_id)}"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 16l-5-5h3V4h4v7h3l-5 5zm-7 2h14v2H5v-2z"/></svg><span>Download</span></button>`
      );
    }
    if (state.isAdmin) {
      linksHtml.push(
        `<button type="button" class="btn-subtle btn-subtle--danger js-delete-vod-btn" data-vod-id="${escapeHtml(vod.vod_id)}">Delete</button>`
      );
    }
    el.deckLinks.innerHTML = linksHtml.join('');
    el.deckLinks.querySelectorAll('.js-open-vod-dl').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        openVodDownloadModal(vod);
      });
    });
    el.deckLinks.querySelectorAll('.js-delete-vod-btn').forEach((btn) => {
      btn.addEventListener('click', () => openDeleteVodModal(vod));
    });
  }

  /* ------------------------------------------------------------------------
     Synced Bottom-Left Twitch Chat Overlay (YouTube IFrame Player API)
     ------------------------------------------------------------------------ */

  function ensureYouTubeIframeApi() {
    if (window.YT && typeof window.YT.Player === 'function') {
      return Promise.resolve(window.YT);
    }
    if (ytApiPromise) return ytApiPromise;
    ytApiPromise = new Promise((resolve) => {
      const prevReady = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => {
        if (typeof prevReady === 'function') {
          try { prevReady(); } catch (_) {}
        }
        resolve(window.YT);
      };
      const tag = document.createElement('script');
      tag.src = 'https://www.youtube.com/iframe_api';
      tag.async = true;
      document.head.appendChild(tag);
    });
    return ytApiPromise;
  }

  const VOLUME_STORAGE_KEY = 'vods_player_volume_v1';
  const spriteCache = new Map();

  function getSavedVolume() {
    try {
      const raw = localStorage.getItem(VOLUME_STORAGE_KEY);
      if (!raw) return { volume: 1.0, muted: false, lastVolume: 1.0 };
      const p = JSON.parse(raw);
      const v = typeof p.volume === 'number' ? Math.min(1, Math.max(0, p.volume)) : 1.0;
      const lv = typeof p.lastVolume === 'number' ? Math.min(1, Math.max(0, p.lastVolume)) : v;
      return { volume: v, muted: Boolean(p.muted), lastVolume: lv > 0 ? lv : v };
    } catch (_) {
      return { volume: 1.0, muted: false, lastVolume: 1.0 };
    }
  }

  function saveVolumeSetting(volume, muted) {
    try {
      const v = Math.min(1, Math.max(0, Number(volume)));
      const safe = Number.isFinite(v) ? v : 1.0;
      const prev = getSavedVolume();
      // Remember the last non-zero level so unmuting after dragging the
      // slider to 0 (or muting in an embedded player) restores it instead
      // of jumping to a fixed default.
      const lastVolume = safe > 0 ? safe : prev.lastVolume || prev.volume || 1.0;
      const next = JSON.stringify({ volume: safe, muted: Boolean(muted), lastVolume });
      if (localStorage.getItem(VOLUME_STORAGE_KEY) === next) return;
      localStorage.setItem(VOLUME_STORAGE_KEY, next);
    } catch (_) {}
  }

  const LIVE_UNMUTED_STORAGE_KEY = 'vods_live_unmuted_v1';

  // Set only after real unmuted live playback is observed (poll below).
  // Chrome's sticky activation resets every fresh visit, so this flag
  // is how returning viewers who previously unmuted get sound-on
  // autoplay again (high-MEI regulars) instead of a silent mount.
  function getLiveUnmutedFlag() {
    try {
      return localStorage.getItem(LIVE_UNMUTED_STORAGE_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function setLiveUnmutedFlag(v) {
    try {
      if (v) localStorage.setItem(LIVE_UNMUTED_STORAGE_KEY, '1');
      else localStorage.removeItem(LIVE_UNMUTED_STORAGE_KEY);
    } catch (_) {}
  }

  async function copyTextToClipboard(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  async function copyCurrentTimestampLink() {
    if (state.isWatchingLive || !state.activeVodId) return false;
    let tSec = null;
    if (activeVideoEl) {
      tSec = Math.floor(Number(activeVideoEl.currentTime) || 0);
    } else if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function') {
      try {
        const vodNow = state.vods.find((v) => String(v.vod_id) === String(state.activeVodId));
        const partsNow = getParts(vodNow);
        const partNow = partsNow[state.activePartIndex] || null;
        tSec = Math.floor(
          (Number(partNow && partNow.start_sec) || 0) + (Number(ytPlayer.getCurrentTime()) || 0)
        );
      } catch (_) {
        return false;
      }
    }
    if (tSec === null || !Number.isFinite(tSec) || tSec < 0) return false;
    const url = `${window.location.origin}/vod/${encodeURIComponent(state.activeVodId)}?t=${tSec}`;
    const copied = await copyTextToClipboard(url);
    if (copied) flashSkipToast(`Timestamp ${formatTimecode(tSec)} copied`);
    return copied;
  }

  async function loadVodSprites(vodId) {
    const key = String(vodId || '');
    if (!key) return null;
    if (spriteCache.has(key)) return spriteCache.get(key);
    try {
      const resp = await fetch(`/api/vods/${encodeURIComponent(key)}/sprites`, {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) {
        spriteCache.set(key, null);
        return null;
      }
      const data = await resp.json();
      const valid = data && data.ok && Array.isArray(data.sheets) && data.sheets.length > 0 ? data : null;
      spriteCache.set(key, valid);
      return valid;
    } catch (_) {
      spriteCache.set(key, null);
      return null;
    }
  }

  const PLAYBACK_STORAGE_KEY = 'vods_playback_progress_v1';

  function readPlaybackMap() {
    try {
      const raw = localStorage.getItem(PLAYBACK_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function writePlaybackMap(map) {
    try {
      const entries = Object.entries(map || {})
        .filter(([, v]) => v && typeof v.t === 'number')
        .sort((a, b) => (Number(b[1].ts) || 0) - (Number(a[1].ts) || 0))
        .slice(0, 100);
      localStorage.setItem(PLAYBACK_STORAGE_KEY, JSON.stringify(Object.fromEntries(entries)));
    } catch (_) {}
  }

  function getSavedPlayback(vodId) {
    if (!vodId) return null;
    const entry = readPlaybackMap()[String(vodId)];
    if (!entry || typeof entry.t !== 'number' || entry.t < 8) return null;
    return entry;
  }

  function clearSavedPlayback(vodId) {
    if (!vodId) return;
    const map = readPlaybackMap();
    const key = String(vodId);
    if (key in map) {
      delete map[key];
      writePlaybackMap(map);
    }
  }

  function savePlaybackPosition(vodId, timeSec, durationSec, partIndex) {
    if (!vodId || state.isWatchingLive) return;
    const t = Number(timeSec) || 0;
    const dur = Number(durationSec) || 0;
    if (t < 8) return;
    if (dur > 60 && t >= dur - 35) {
      clearSavedPlayback(vodId);
      return;
    }
    const map = readPlaybackMap();
    map[String(vodId)] = {
      t: Math.floor(t),
      dur: Math.floor(dur),
      part: Number(partIndex) || 0,
      ts: Date.now(),
    };
    writePlaybackMap(map);
  }

  function flushActiveVodProgress() {
    if (state.isWatchingLive || !state.activeVodId) return;
    const vod = state.vods.find((v) => String(v.vod_id) === String(state.activeVodId));
    const fallbackDur = Number(vod && vod.duration_sec) || 0;
    if (activeVideoEl) {
      const t = Number(activeVideoEl.currentTime) || 0;
      const d = Number(activeVideoEl.duration) || fallbackDur;
      savePlaybackPosition(state.activeVodId, t, d, state.activePartIndex);
    } else if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function') {
      try {
        const t = Number(ytPlayer.getCurrentTime()) || 0;
        const d = (typeof ytPlayer.getDuration === 'function' ? Number(ytPlayer.getDuration()) : 0) || fallbackDur;
        savePlaybackPosition(state.activeVodId, t, d, state.activePartIndex);
      } catch (_) {}
    }
  }

  function flashSkipToast(label) {
    const toast = el.monitorViewport ? el.monitorViewport.querySelector('.player-skip-toast') : null;
    if (!toast) return;
    toast.textContent = label;
    toast.classList.add('is-visible');
    if (skipToastTimer) clearTimeout(skipToastTimer);
    skipToastTimer = setTimeout(() => {
      toast.classList.remove('is-visible');
    }, 550);
  }

  function skipActiveVodBy(deltaSec) {
    if (state.isWatchingLive || !state.activeVodId) return false;
    const delta = Number(deltaSec) || 0;
    if (!delta) return false;

    if (activeVideoEl) {
      const cur = Number(activeVideoEl.currentTime) || 0;
      const dur = Number(activeVideoEl.duration);
      let next = Math.max(0, cur + delta);
      if (Number.isFinite(dur) && dur > 0) {
        next = Math.min(dur, next);
      }
      activeVideoEl.currentTime = next;
      renderChatAtTime(state.chatPartStartSec + next);
      flushActiveVodProgress();
      flashSkipToast(delta > 0 ? `+${delta}s` : `${delta}s`);
      return true;
    }

    if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function' && typeof ytPlayer.seekTo === 'function') {
      try {
        const cur = Number(ytPlayer.getCurrentTime()) || 0;
        const dur = typeof ytPlayer.getDuration === 'function' ? Number(ytPlayer.getDuration()) : 0;
        let next = Math.max(0, cur + delta);
        if (Number.isFinite(dur) && dur > 0) {
          next = Math.min(dur, next);
        }
        ytPlayer.seekTo(next, true);
        renderChatAtTime(state.chatPartStartSec + next);
        flushActiveVodProgress();
        flashSkipToast(delta > 0 ? `+${delta}s` : `${delta}s`);
        return true;
      } catch (_) {}
    }
    return false;
  }

  function destroyChatPlayer() {
    flushActiveVodProgress();
    activeVideoEl = null;
    if (chatPollTimer) {
      clearInterval(chatPollTimer);
      chatPollTimer = null;
    }
    if (liveVolumePollTimer) {
      clearInterval(liveVolumePollTimer);
      liveVolumePollTimer = null;
    }
    if (liveTwitchPlayer) {
      try {
        if (typeof liveTwitchPlayer.destroy === 'function') liveTwitchPlayer.destroy();
      } catch (_) {}
      liveTwitchPlayer = null;
    }
    if (ytPlayer) {
      try { ytPlayer.destroy(); } catch (_) {}
      ytPlayer = null;
    }
    ytPlayerReady = false;
    if (hlsPlayer) {
      try { hlsPlayer.destroy(); } catch (_) {}
      hlsPlayer = null;
    }
    state.chatLastIdx = -2;
  }

  function updateChatToggleUi() {
    if (el.theaterStage) {
      el.theaterStage.classList.toggle('is-live-stream', Boolean(state.isWatchingLive));
    }
    if (state.isWatchingLive) {
      const showLiveSide = state.chatMode !== 'off';
      if (el.chatToggleBtn) {
        el.chatToggleBtn.hidden = false;
        el.chatToggleBtn.classList.toggle('is-active', showLiveSide);
        el.chatToggleBtn.textContent = showLiveSide ? 'Hide Chat' : 'Show Chat';
      }
      if (el.theaterStage) {
        el.theaterStage.classList.toggle('is-chat-hidden', !showLiveSide);
      }
      if (el.chatSidebar) {
        el.chatSidebar.hidden = !showLiveSide;
      }
      if (el.chatSidebarMeta) {
        el.chatSidebarMeta.textContent = 'LIVE';
      }
      return;
    }

    const hasChat = Array.isArray(state.chatComments) && state.chatComments.length > 0;
    const showSide = hasChat && state.chatMode !== 'off';

    if (el.chatToggleBtn) {
      el.chatToggleBtn.hidden = !hasChat;
      el.chatToggleBtn.classList.toggle('is-active', showSide);
      el.chatToggleBtn.textContent = showSide ? 'Hide Chat' : 'Show Chat';
    }

    if (el.theaterStage) {
      el.theaterStage.classList.toggle('is-chat-hidden', !showSide);
    }
    if (el.chatSidebar) {
      el.chatSidebar.hidden = !showSide;
    }
    if (el.chatSidebarMeta && hasChat) {
      const countText = `${state.chatComments.length.toLocaleString()} msgs`;
      if (state.activeVodId) {
        el.chatSidebarMeta.innerHTML = `<a class="chat-sidebar-meta-link" href="/vod/${encodeURIComponent(state.activeVodId)}/chat" target="_blank" rel="noopener noreferrer" title="Open full searchable chat log for this VOD">${countText} &nearr;</a>`;
      } else {
        el.chatSidebarMeta.textContent = countText;
      }
    }
  }

  function pickChatColor(name, rawColor) {
    if (rawColor && /^#[0-9a-fA-F]{6}$/.test(rawColor)) {
      const r = parseInt(rawColor.slice(1, 3), 16);
      const g = parseInt(rawColor.slice(3, 5), 16);
      const b = parseInt(rawColor.slice(5, 7), 16);
      const lum = 0.299 * r + 0.587 * g + 0.114 * b;
      if (lum >= 75) return rawColor;
    }
    let hash = 0;
    const str = String(name || '');
    for (let i = 0; i < str.length; i += 1) {
      hash = ((hash << 5) - hash + str.charCodeAt(i)) | 0;
    }
    return CHAT_FALLBACK_COLORS[Math.abs(hash) % CHAT_FALLBACK_COLORS.length];
  }

  function findLastCommentIndexAt(comments, targetSec) {
    let lo = 0;
    let hi = comments.length - 1;
    let ans = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (comments[mid][0] <= targetSec) {
        ans = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    return ans;
  }

  function renderTextWithThirdPartyEmotes(text) {
    const raw = String(text || '');
    if (!raw || thirdPartyEmotes.size === 0) {
      return escapeHtml(raw);
    }
    const tokens = raw.split(/(\s+)/);
    const out = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const tok = tokens[i];
      if (!tok) continue;
      const cleanTok = tok.replace(/[\u034f\u200b\u200c\u200d\ufeff\u{e0000}-\u{e007f}]/gu, '');
      const emoteUrl = thirdPartyEmotes.get(tok) || (cleanTok ? thirdPartyEmotes.get(cleanTok) : '');
      if (emoteUrl) {
        const safeName = escapeHtml(tok);
        out.push(
          `<img class="chat-emote" src="${escapeHtml(emoteUrl)}" alt="${safeName}" title="${safeName}" loading="lazy">`
        );
      } else {
        out.push(escapeHtml(tok));
      }
    }
    return out.join('');
  }

  const EMOTES_STORAGE_KEY = 'vods_7tv_emotes_v2';
  const EMOTES_STORAGE_TTL_MS = 30 * 60 * 1000;

  function hydrateEmotesFromStorage() {
    try {
      const raw = window.localStorage.getItem(EMOTES_STORAGE_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.emotes !== 'object') return false;
      const entries = Object.entries(parsed.emotes);
      if (!entries.length) return false;
      entries.forEach(([name, url]) => {
        if (name && url) thirdPartyEmotes.set(name, url);
      });
      const ts = Number(parsed.ts) || 0;
      return (Date.now() - ts) < EMOTES_STORAGE_TTL_MS;
    } catch (_) {
      return false;
    }
  }

  async function loadThirdPartyEmotes() {
    const isFresh = hydrateEmotesFromStorage();
    if (isFresh && thirdPartyEmotes.size > 0) {
      return;
    }
    try {
      const resp = await fetch('/api/emotes', {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const map = data && data.emotes;
      if (!map || typeof map !== 'object') return;
      let changed = false;
      Object.entries(map).forEach(([name, url]) => {
        if (name && url && thirdPartyEmotes.get(name) !== url) {
          thirdPartyEmotes.set(name, url);
          changed = true;
        }
      });
      try {
        window.localStorage.setItem(
          EMOTES_STORAGE_KEY,
          JSON.stringify({ ts: Date.now(), emotes: map })
        );
      } catch (_) {}
      // Re-render current VOD chat window if already active so 7TV emotes appear immediately
      if (changed && !state.isWatchingLive && state.chatComments && state.chatMode !== 'off') {
        state.chatLastIdx = -2;
        let t = state.chatPartStartSec;
        if (activeVideoEl) {
          t = state.chatPartStartSec + (Number(activeVideoEl.currentTime) || 0);
        } else if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function') {
          try { t = state.chatPartStartSec + (Number(ytPlayer.getCurrentTime()) || 0); } catch (_) {}
        }
        renderChatAtTime(t);
      }
    } catch (_) {}
  }

  const BADGES_STORAGE_KEY = 'vods_twitch_badges_v1';
  const BADGES_STORAGE_TTL_MS = 6 * 60 * 60 * 1000;

  function hydrateBadgesFromStorage() {
    try {
      const raw = window.localStorage.getItem(BADGES_STORAGE_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.badges !== 'object') return false;
      const entries = Object.entries(parsed.badges);
      if (!entries.length) return false;
      entries.forEach(([key, val]) => {
        if (key && Array.isArray(val) && val[0]) {
          twitchBadges.set(key, val);
        }
      });
      const ts = Number(parsed.ts) || 0;
      return (Date.now() - ts) < BADGES_STORAGE_TTL_MS;
    } catch (_) {
      return false;
    }
  }

  async function loadTwitchBadges() {
    const isFresh = hydrateBadgesFromStorage();
    if (isFresh && twitchBadges.size > 0) {
      return;
    }
    try {
      const resp = await fetch('/api/badges', {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const map = data && data.badges;
      if (!map || typeof map !== 'object') return;
      let changed = false;
      Object.entries(map).forEach(([key, val]) => {
        if (key && Array.isArray(val) && val[0]) {
          const prev = twitchBadges.get(key);
          if (!prev || prev[0] !== val[0]) {
            twitchBadges.set(key, val);
            changed = true;
          }
        }
      });
      try {
        window.localStorage.setItem(
          BADGES_STORAGE_KEY,
          JSON.stringify({ ts: Date.now(), badges: map })
        );
      } catch (_) {}
      if (changed && !state.isWatchingLive && state.chatComments && state.chatMode !== 'off') {
        state.chatLastIdx = -2;
        let t = state.chatPartStartSec;
        if (activeVideoEl) {
          t = state.chatPartStartSec + (Number(activeVideoEl.currentTime) || 0);
        } else if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function') {
          try { t = state.chatPartStartSec + (Number(ytPlayer.getCurrentTime()) || 0); } catch (_) {}
        }
        renderChatAtTime(t);
      }
    } catch (_) {}
  }

  function resolveChatBadge(badgeKey) {
    if (!badgeKey || twitchBadges.size === 0) return null;
    const direct = twitchBadges.get(badgeKey);
    if (direct) return direct;
    const slash = badgeKey.indexOf('/');
    if (slash < 1) return null;
    const setId = badgeKey.slice(0, slash);
    const ver = badgeKey.slice(slash + 1);
    if (setId === 'subscriber') {
      const num = parseInt(ver, 10);
      if (Number.isFinite(num) && num >= 2000) {
        const base = twitchBadges.get(`subscriber/${num % 1000}`);
        if (base) return base;
      }
      return twitchBadges.get('subscriber/0') || twitchBadges.get('subscriber/1') || null;
    }
    return twitchBadges.get(`${setId}/1`) || twitchBadges.get(`${setId}/0`) || null;
  }

  function renderChatBadgesHtml(badgeKeys) {
    if (!Array.isArray(badgeKeys) || !badgeKeys.length || twitchBadges.size === 0) {
      return '';
    }
    const imgs = [];
    for (let k = 0; k < badgeKeys.length; k += 1) {
      const info = resolveChatBadge(String(badgeKeys[k] || ''));
      if (!info || !info[0]) continue;
      const url = escapeHtml(String(info[0]));
      const title = escapeHtml(String(info[1] || badgeKeys[k]));
      imgs.push(
        `<img class="chat-badge" src="${url}" alt="${title}" title="${title}" loading="lazy">`
      );
    }
    return imgs.length ? `<span class="chat-badges">${imgs.join('')}</span>` : '';
  }

  function buildChatRowsHtml(comments, startIdx, endIdx, includeTimestamp) {
    const rows = [];
    for (let i = startIdx; i <= endIdx; i += 1) {
      const entry = comments[i];
      const displayTs = Math.max(0, (Number(entry[0]) || 0) - (Number(state.chatDisplayOffsetSec) || 0));
      const ts = includeTimestamp ? `<span class="chat-ts">${formatTimecode(displayTs)}</span>` : '';
      const name = entry[1] || 'Anonymous';
      const color = pickChatColor(name, entry[2]);
      const frags = Array.isArray(entry[3]) ? entry[3] : [];
      const badgesHtml = renderChatBadgesHtml(entry[4]);
      const bodyParts = [];

      for (let j = 0; j < frags.length; j += 1) {
        const f = frags[j];
        if (Array.isArray(f)) {
          const emoteId = encodeURIComponent(String(f[0] || ''));
          const alt = escapeHtml(String(f[1] || ''));
          bodyParts.push(
            `<img class="chat-emote" src="https://static-cdn.jtvnw.net/emoticons/v2/${emoteId}/default/dark/2.0" alt="${alt}" title="${alt}" loading="lazy">`
          );
        } else {
          bodyParts.push(renderTextWithThirdPartyEmotes(String(f)));
        }
      }

      rows.push(
        `<p class="chat-msg">${ts}${badgesHtml}<span class="chat-user" style="color:${color}">${escapeHtml(name)}:</span><span class="chat-text">${bodyParts.join('')}</span></p>`
      );
    }
    return rows.join('');
  }

  function renderChatAtTime(vodTimeSec) {
    const comments = state.chatComments;
    if (!comments || !comments.length) return;
    if (state.chatMode === 'off') return;

    const idx = findLastCommentIndexAt(comments, vodTimeSec);
    if (idx === state.chatLastIdx) return;
    state.chatLastIdx = idx;

    if (state.chatMode === 'side' && el.chatSidebarList) {
      if (idx < 0) {
        el.chatSidebarList.innerHTML = '<div class="chat-sidebar-empty">Chat messages will appear as the stream plays.</div>';
        return;
      }
      const startIdx = Math.max(0, idx - 59);
      el.chatSidebarList.innerHTML = buildChatRowsHtml(comments, startIdx, idx, false);
      el.chatSidebarList.scrollTop = el.chatSidebarList.scrollHeight;
      return;
    }

    const listEl = document.getElementById('chat-overlay-list');
    const overlayEl = document.getElementById('chat-overlay');
    if (!listEl || !overlayEl) return;

    if (idx < 0) {
      listEl.innerHTML = '';
      overlayEl.hidden = true;
      return;
    }

    overlayEl.hidden = false;
    const startIdx = Math.max(0, idx - 13);
    listEl.innerHTML = buildChatRowsHtml(comments, startIdx, idx, false);
  }

  async function loadVodChat(vodId) {
    const key = String(vodId);
    if (chatCache.has(key)) {
      return chatCache.get(key);
    }
    try {
      const resp = await fetch(`/api/vods/${encodeURIComponent(key)}/chat?v=2`, {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) {
        chatCache.set(key, null);
        return null;
      }
      const data = await resp.json();
      const comments = Array.isArray(data && data.comments) ? data.comments : [];
      chatCache.set(key, comments.length ? comments : null);
      return comments.length ? comments : null;
    } catch (_) {
      chatCache.set(key, null);
      return null;
    }
  }

  function startChatSyncLoop() {
    if (chatPollTimer) clearInterval(chatPollTimer);
    chatPollTimer = setInterval(() => {
      if (!ytPlayer || typeof ytPlayer.getCurrentTime !== 'function') return;
      try {
        const t = Number(ytPlayer.getCurrentTime()) || 0;
        renderChatAtTime(state.chatPartStartSec + t);
        flushActiveVodProgress();
      } catch (_) {}
      // YouTube has no volumechange event we can hook: poll its volume so
      // changes made in the embedded player's own controls are cached to
      // localStorage too (restore happens in onReady). saveVolumeSetting
      // dedupes unchanged values.
      try {
        if (typeof ytPlayer.getVolume === 'function' && typeof ytPlayer.isMuted === 'function') {
          const v = Number(ytPlayer.getVolume());
          if (Number.isFinite(v)) saveVolumeSetting(v / 100, Boolean(ytPlayer.isMuted()));
        }
      } catch (_) {}
    }, 250);
  }

  async function initChatForActivePlayer(vod, activePart, iframeId, nonce, timestampSec) {
    const chatOffset = Number(vod && vod.chat_offset_sec) || 0;
    state.chatVodId = String(vod.vod_id);
    state.chatPartStartSec = (Number(activePart.start_sec) || 0) + chatOffset;
    state.chatDisplayOffsetSec = chatOffset;
    state.chatComments = null;
    state.chatLastIdx = -2;
    updateChatToggleUi();

    const saved = getSavedPlayback(vod.vod_id);
    const resumeTarget =
      Number.isFinite(timestampSec) && timestampSec >= 0
        ? Math.max(0, timestampSec - (Number(activePart && activePart.start_sec) || 0))
        : saved && Number(saved.part || 0) === Number(state.activePartIndex || 0)
          ? saved.t
          : 0;

    try {
      const YT = await ensureYouTubeIframeApi();
      if (nonce === chatRenderNonce) {
        const iframeEl = document.getElementById(iframeId);
        if (iframeEl) {
          ytPlayer = new YT.Player(iframeId, {
            host: 'https://www.youtube-nocookie.com',
            events: {
              onReady: () => {
                if (nonce !== chatRenderNonce) return;
                ytPlayerReady = true;
                const svVol = getSavedVolume();
                try {
                  if (typeof ytPlayer.setVolume === 'function') ytPlayer.setVolume(Math.round(svVol.volume * 100));
                  if (svVol.muted && typeof ytPlayer.mute === 'function') ytPlayer.mute();
                } catch (_) {}
                startChatSyncLoop();
              },
              onStateChange: (ev) => {
                if (nonce !== chatRenderNonce || !ytPlayer) return;
                if (ev && ev.data === 0) {
                  // Auto-advance to the next YouTube part when the current part finishes
                  const partsList = getParts(vod);
                  const nextIdx = (Number(state.activePartIndex) || 0) + 1;
                  if (nextIdx < partsList.length && partsList[nextIdx] && partsList[nextIdx].state === 'ready') {
                    clearSavedPlayback(vod.vod_id);
                    selectVod(vod.vod_id, nextIdx, { replaceUrl: false, explicitPart: true, userInitiated: true });
                    return;
                  }
                }
                try {
                  const t = Number(ytPlayer.getCurrentTime()) || 0;
                  renderChatAtTime(state.chatPartStartSec + t);
                  flushActiveVodProgress();
                } catch (_) {}
              },
            },
          });
        }
      }
    } catch (_) {}

    const comments = await loadVodChat(vod.vod_id);
    if (nonce !== chatRenderNonce) return;
    state.chatComments = comments;
    updateChatToggleUi();
    if (comments && comments.length) {
      renderChatAtTime(state.chatPartStartSec + resumeTarget);
    }
  }

  async function initChatForHlsPlayer(vod, videoEl, nonce) {
    const chatOffset = Number(vod && vod.chat_offset_sec) || 0;
    state.chatVodId = String(vod.vod_id);
    state.chatPartStartSec = chatOffset;
    state.chatDisplayOffsetSec = chatOffset;
    state.chatComments = null;
    state.chatLastIdx = -2;
    updateChatToggleUi();

    const comments = await loadVodChat(vod.vod_id);
    if (nonce !== chatRenderNonce) return;

    state.chatComments = comments;
    updateChatToggleUi();
    if (!comments || !comments.length) return;

    renderChatAtTime(chatOffset + (Number(videoEl.currentTime) || 0));
    const sync = () => {
      if (nonce !== chatRenderNonce) return;
      renderChatAtTime(chatOffset + (Number(videoEl.currentTime) || 0));
    };
    videoEl.addEventListener('timeupdate', sync);
    videoEl.addEventListener('seeked', sync);
  }

  function renderMonitorViewport(vod, activePart, partIndex, isMultiPart, useHls, opts) {
    chatRenderNonce += 1;
    const nonce = chatRenderNonce;
    destroyChatPlayer();

    const introEndSec = Number(vod && vod.intro_end_sec) || 0;

    if (useHls && vod.hls_url) {
      const videoId = `hls-player-${nonce}`;
      const saved = getSavedPlayback(vod.vod_id);
      const resumeSec = saved ? Number(saved.t) || 0 : 0;
      const fallbackDur = Number(vod.duration_sec) || 0;
      // Explicit part selection (card chip / tape button / ?part= deep link):
      // land exactly at that part's start on the site timeline instead of
      // the generic resume point. Part 1 starts at the Skip Intro point.
      const explicitPartRange =
        opts && opts.explicitPart && isMultiPart && activePart
          ? getPartSiteRange(vod, activePart, partIndex, getParts(vod))
          : null;
      const explicitTimestampSec =
        opts && Number.isFinite(opts.timestampSec) && opts.timestampSec >= 0
          ? opts.timestampSec
          : null;
      const explicitSeekSec =
        explicitTimestampSec !== null
          ? explicitTimestampSec
          : explicitPartRange
            ? explicitPartRange.startSec
            : null;

      const skipBtnHtml = introEndSec > 5
        ? `<button type="button" id="skip-intro-${nonce}" class="skip-intro-btn" title="Skip to ${formatTimecode(introEndSec)}">
             <span>Skip Intro</span>
             <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M5 5l9 7-9 7V5zm10 0l7 5.5V5h2v14h-2v-5.5L15 19V5z"/></svg>
           </button>`
        : '';
      const resumeBannerHtml = resumeSec >= 8 && explicitSeekSec === null
        ? `<div id="resume-banner-${nonce}" class="player-resume-banner">
             <span>Resumed at <strong class="mono-num">${formatTimecode(resumeSec)}</strong></span>
             <button type="button" id="resume-reset-${nonce}" class="player-resume-reset-btn">Start Over</button>
           </div>`
        : '';
      const introMarkPct = introEndSec > 5 && fallbackDur > introEndSec ? ((introEndSec / fallbackDur) * 100).toFixed(2) : '';

      el.monitorViewport.classList.add('is-controls-visible');
      el.monitorViewport.classList.remove('is-cursor-hidden');
      el.monitorViewport.innerHTML = `
        <video id="${videoId}" class="monitor-iframe" playsinline preload="metadata"></video>
        <div class="cinema-click-layer" id="cinema-surface-${nonce}"></div>
        <button type="button" class="cinema-big-play" id="cinema-big-play-${nonce}" title="Play (Space)">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>
        </button>
        <div class="player-skip-toast" aria-hidden="true"></div>
        ${resumeBannerHtml}
        ${skipBtnHtml}
        <div class="cinema-controls" id="cinema-controls-${nonce}">
          <div class="cinema-timeline-wrap" id="cinema-tl-wrap-${nonce}">
            <div class="cinema-preview-card" id="cinema-preview-${nonce}" hidden>
              <div class="cinema-preview-thumb" id="cinema-preview-thumb-${nonce}" hidden></div>
              <span class="cinema-preview-time" id="cinema-preview-time-${nonce}">00:00:00</span>
            </div>
            <div class="cinema-timeline-track">
              <div class="cinema-timeline-buf" id="cinema-tl-buf-${nonce}"></div>
              <div class="cinema-timeline-hover" id="cinema-tl-hover-${nonce}"></div>
              <div class="cinema-timeline-fill" id="cinema-tl-fill-${nonce}"></div>
              ${introMarkPct ? `<div class="cinema-timeline-intro-mark" id="cinema-tl-intro-${nonce}" style="left:${introMarkPct}%" title="Intro ends at ${formatTimecode(introEndSec)}"></div>` : ''}
              <div class="cinema-timeline-thumb" id="cinema-tl-thumb-${nonce}"></div>
            </div>
          </div>
          <div class="cinema-bar">
            <div class="cinema-bar-left">
              <button type="button" class="cinema-ctrl-btn" id="cinema-play-${nonce}" title="Play / Pause (Space)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>
              </button>
              <button type="button" class="cinema-ctrl-btn" id="cinema-back30-${nonce}" title="Rewind 10s (J or â†)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 5V1L7 6l5 5V7a6 6 0 1 1-6 6H4a8 8 0 1 0 8-8z"/></svg>
                <span>-10s</span>
              </button>
              <button type="button" class="cinema-ctrl-btn" id="cinema-fwd30-${nonce}" title="Forward 30s (L or â†’)">
                <span>+30s</span>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 5V1l5 5-5 5V7a6 6 0 1 0 6 6h2a8 8 0 1 1-8-8z"/></svg>
              </button>
              <div class="cinema-vol-group">
                <button type="button" class="cinema-ctrl-btn" id="cinema-mute-${nonce}" title="Mute / Unmute (M)"></button>
                <input type="range" class="cinema-vol-slider" id="cinema-vol-${nonce}" min="0" max="1" step="0.01" aria-label="Volume">
              </div>
              <span class="cinema-time-display" id="cinema-time-${nonce}">00:00:00 / ${formatTimecode(fallbackDur)}</span>
            </div>
            <div class="cinema-bar-right">
              <button type="button" class="cinema-ctrl-btn mono-num" id="cinema-speed-${nonce}" title="Playback speed">1x</button>
              <button type="button" class="cinema-ctrl-btn" id="cinema-pip-${nonce}" title="Picture-in-Picture" hidden>
                <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M19 7h-8v6h8V7zm2-4H3c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H3V5h18v14z"/></svg>
              </button>
              <button type="button" class="cinema-ctrl-btn" id="cinema-fs-${nonce}" title="Fullscreen (F)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>
              </button>
            </div>
          </div>
        </div>
      `;

      const videoEl = document.getElementById(videoId);
      const surfaceEl = document.getElementById(`cinema-surface-${nonce}`);
      const bigPlayBtn = document.getElementById(`cinema-big-play-${nonce}`);
      const controlsEl = document.getElementById(`cinema-controls-${nonce}`);
      const playBtn = document.getElementById(`cinema-play-${nonce}`);
      const back30Btn = document.getElementById(`cinema-back30-${nonce}`);
      const fwd30Btn = document.getElementById(`cinema-fwd30-${nonce}`);
      const muteBtn = document.getElementById(`cinema-mute-${nonce}`);
      const volSlider = document.getElementById(`cinema-vol-${nonce}`);
      const timeLabel = document.getElementById(`cinema-time-${nonce}`);
      const speedBtn = document.getElementById(`cinema-speed-${nonce}`);
      const pipBtn = document.getElementById(`cinema-pip-${nonce}`);
      const fsBtn = document.getElementById(`cinema-fs-${nonce}`);
      const tlWrap = document.getElementById(`cinema-tl-wrap-${nonce}`);
      const tlBuf = document.getElementById(`cinema-tl-buf-${nonce}`);
      const tlHover = document.getElementById(`cinema-tl-hover-${nonce}`);
      const tlFill = document.getElementById(`cinema-tl-fill-${nonce}`);
      const tlIntro = document.getElementById(`cinema-tl-intro-${nonce}`);
      const tlThumb = document.getElementById(`cinema-tl-thumb-${nonce}`);
      const previewCard = document.getElementById(`cinema-preview-${nonce}`);
      const previewThumb = document.getElementById(`cinema-preview-thumb-${nonce}`);
      const previewTime = document.getElementById(`cinema-preview-time-${nonce}`);
      const skipBtn = document.getElementById(`skip-intro-${nonce}`);
      const resumeBanner = document.getElementById(`resume-banner-${nonce}`);
      const resumeResetBtn = document.getElementById(`resume-reset-${nonce}`);

      if (videoEl) {
        activeVideoEl = videoEl;

        const initialVol = getSavedVolume();
        // Without sticky activation (fresh load / return visit with no
        // click yet), Chrome rejects unmuted play() and the VOD sits
        // paused. Mount muted instead and restore the saved sound on
        // the first gesture anywhere on the page.
        const vodHasActivation = Boolean(
          navigator.userActivation && navigator.userActivation.hasBeenActive
        );
        const vodForceMuted = !vodHasActivation && !initialVol.muted;
        videoEl.volume = initialVol.volume;
        videoEl.muted = vodForceMuted ? true : initialVol.muted;
        if (volSlider) volSlider.value = String(videoEl.muted ? 0 : initialVol.volume);

        const renderVolIcon = () => {
          if (!muteBtn) return;
          const v = videoEl.muted ? 0 : Number(videoEl.volume);
          if (v <= 0.001) {
            muteBtn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M16.5 12A4.5 4.5 0 0 0 14 7.97v2.21l2.45 2.45c.03-.2.05-.41.05-.63zm2.5 0c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.796 8.796 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3 3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a8.99 8.99 0 0 0 3.69-1.81L19.73 21 21 19.73l-9-9L4.27 3zM12 4 9.91 6.09 12 8.18V4z"/></svg>';
          } else if (v < 0.5) {
            muteBtn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M18.5 12A4.5 4.5 0 0 0 16 7.97v8.05c1.48-.73 2.5-2.25 2.5-4.02zM5 9v6h4l5 5V4L9 9H5z"/></svg>';
          } else {
            muteBtn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 7.97v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/></svg>';
          }
        };
        renderVolIcon();

        let suppressNextVolumeSave = false;
        videoEl.addEventListener('volumechange', () => {
          if (nonce !== chatRenderNonce) return;
          if (volSlider) {
            volSlider.value = String(videoEl.muted ? 0 : videoEl.volume);
          }
          renderVolIcon();
          if (suppressNextVolumeSave) {
            suppressNextVolumeSave = false;
            return;
          }
          saveVolumeSetting(videoEl.volume, videoEl.muted);
        });

        if (muteBtn) {
          muteBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (videoEl.muted || videoEl.volume === 0) {
              videoEl.muted = false;
              if (videoEl.volume === 0) {
                const last = getSavedVolume().lastVolume;
                videoEl.volume = last > 0 ? last : 0.75;
              }
            } else {
              videoEl.muted = true;
            }
            saveVolumeSetting(videoEl.volume, videoEl.muted);
          });
        }
        if (volSlider) {
          volSlider.addEventListener('input', (e) => {
            e.stopPropagation();
            const val = Math.min(1, Math.max(0, parseFloat(volSlider.value) || 0));
            videoEl.volume = val;
            videoEl.muted = val === 0;
            saveVolumeSetting(videoEl.volume, videoEl.muted);
          });
        }

        let autoplayAttempted = false;
        const tryStartVodPlayback = () => {
          if (autoplayAttempted || nonce !== chatRenderNonce) return;
          autoplayAttempted = true;
          try {
            const p = videoEl.play();
            if (p && typeof p.catch === 'function') {
              p.catch(() => {
                // Sound-on autoplay rejected (no activation yet): retry
                // muted so playback still starts; the first gesture
                // below restores the saved sound.
                try {
                  if (!videoEl.muted) {
                    suppressNextVolumeSave = true;
                    videoEl.muted = true;
                    const p2 = videoEl.play();
                    if (p2 && typeof p2.catch === 'function') p2.catch(() => {});
                  }
                } catch (_) {}
              });
            }
          } catch (_) {}
        };

        if (vodForceMuted) {
          const restoreVodSound = () => {
            try {
              if (nonce !== chatRenderNonce) return;
              videoEl.muted = false;
              if (videoEl.volume === 0) {
                videoEl.volume = initialVol.lastVolume > 0 ? initialVol.lastVolume : 0.75;
              }
            } catch (_) {}
          };
          window.addEventListener('pointerdown', restoreVodSound, { once: true });
          window.addEventListener('keydown', restoreVodSound, { once: true });
        }

        if (window.Hls && window.Hls.isSupported()) {
          hlsPlayer = new window.Hls({
            enableWorker: true,
            startPosition:
              explicitSeekSec !== null && explicitSeekSec > 0
                ? explicitSeekSec
                : resumeSec >= 8
                  ? resumeSec
                  : -1,
          });
          hlsPlayer.loadSource(vod.hls_url);
          hlsPlayer.attachMedia(videoEl);
          if (window.Hls.Events && window.Hls.Events.MANIFEST_PARSED) {
            hlsPlayer.on(window.Hls.Events.MANIFEST_PARSED, tryStartVodPlayback);
          }
        } else if (videoEl.canPlayType('application/vnd.apple.mpegurl')) {
          videoEl.src = vod.hls_url;
          videoEl.addEventListener('loadedmetadata', tryStartVodPlayback, { once: true });
        }

        const getEffectiveDur = () => {
          const d = Number(videoEl.duration);
          return Number.isFinite(d) && d > 0 ? d : fallbackDur;
        };

        let controlsIdleTimer = null;
        let isScrubbing = false;
        let hoveringControls = false;

        const isPointerOverControls = () => {
          try {
            return Boolean(
              (controlsEl && controlsEl.matches(':hover')) ||
              (skipBtn && skipBtn.matches(':hover'))
            );
          } catch (_) {
            return hoveringControls;
          }
        };

        const hideControlsNow = () => {
          if (nonce !== chatRenderNonce) return;
          if (videoEl.paused || videoEl.ended || isScrubbing) return;
          if (isPointerOverControls()) {
            // Pointer is parked over the control bar / Skip Intro. The old
            // code returned here without rescheduling, which dead-ended the
            // only hide attempt: if the matching mouseleave was ever missed
            // (pointer-events flip on hide, touch-hover emulation, leaving
            // the window), every overlay stayed visible forever. Re-check
            // with a live :hover test and hide as soon as it clears.
            controlsIdleTimer = setTimeout(hideControlsNow, 1000);
            return;
          }
          hoveringControls = false;
          el.monitorViewport.classList.remove('is-controls-visible');
          el.monitorViewport.classList.add('is-cursor-hidden');
        };

        const showControls = () => {
          if (nonce !== chatRenderNonce) return;
          el.monitorViewport.classList.add('is-controls-visible');
          el.monitorViewport.classList.remove('is-cursor-hidden');
          if (controlsIdleTimer) clearTimeout(controlsIdleTimer);
          if (!videoEl.paused && !videoEl.ended) {
            controlsIdleTimer = setTimeout(hideControlsNow, 2200);
          }
        };

        if (controlsEl) {
          controlsEl.addEventListener('mouseenter', () => { hoveringControls = true; showControls(); });
          controlsEl.addEventListener('mouseleave', () => { hoveringControls = false; showControls(); });
        }
        if (skipBtn) {
          skipBtn.addEventListener('mouseenter', () => { hoveringControls = true; showControls(); });
          skipBtn.addEventListener('mouseleave', () => { hoveringControls = false; showControls(); });
        }
        el.monitorViewport.addEventListener('mousemove', showControls);
        el.monitorViewport.addEventListener('touchstart', showControls, { passive: true });
        el.monitorViewport.addEventListener('mouseleave', () => {
          if (nonce !== chatRenderNonce) return;
          hoveringControls = false;
          if (!videoEl.paused && !videoEl.ended && !isScrubbing) {
            if (controlsIdleTimer) clearTimeout(controlsIdleTimer);
            el.monitorViewport.classList.remove('is-controls-visible');
            el.monitorViewport.classList.remove('is-cursor-hidden');
          }
        });

        const togglePlay = () => {
          if (videoEl.paused || videoEl.ended) {
            const p = videoEl.play();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          } else {
            videoEl.pause();
          }
        };

        const toggleFullscreen = () => {
          try {
            if (document.fullscreenElement) {
              document.exitFullscreen();
            } else if (el.monitorViewport.requestFullscreen) {
              el.monitorViewport.requestFullscreen();
            } else if (videoEl.webkitEnterFullscreen) {
              videoEl.webkitEnterFullscreen();
            }
          } catch (_) {}
        };

        if (surfaceEl) {
          surfaceEl.addEventListener('click', () => {
            togglePlay();
            showControls();
          });
          surfaceEl.addEventListener('dblclick', (e) => {
            e.preventDefault();
            toggleFullscreen();
          });
        }
        if (bigPlayBtn) bigPlayBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePlay(); });
        if (playBtn) playBtn.addEventListener('click', (e) => { e.stopPropagation(); togglePlay(); });
        if (back30Btn) back30Btn.addEventListener('click', (e) => { e.stopPropagation(); skipActiveVodBy(-10); showControls(); });
        if (fwd30Btn) fwd30Btn.addEventListener('click', (e) => { e.stopPropagation(); skipActiveVodBy(30); showControls(); });
        if (fsBtn) fsBtn.addEventListener('click', (e) => { e.stopPropagation(); toggleFullscreen(); });

        if (pipBtn && document.pictureInPictureEnabled) {
          pipBtn.hidden = false;
          pipBtn.addEventListener('click', async (e) => {
            e.stopPropagation();
            try {
              if (document.pictureInPictureElement) {
                await document.exitPictureInPicture();
              } else {
                await videoEl.requestPictureInPicture();
              }
            } catch (_) {}
          });
        }

        const SPEEDS = [1, 1.25, 1.5, 1.75, 2, 0.75];
        if (speedBtn) {
          speedBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            const curIdx = SPEEDS.indexOf(Number(videoEl.playbackRate) || 1);
            const nextRate = SPEEDS[(curIdx + 1) % SPEEDS.length];
            videoEl.playbackRate = nextRate;
            speedBtn.textContent = `${nextRate}x`;
          });
        }

        const syncPlayIcons = () => {
          const paused = videoEl.paused || videoEl.ended;
          if (bigPlayBtn) bigPlayBtn.hidden = !paused;
          if (playBtn) {
            playBtn.innerHTML = paused
              ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>'
              : '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';
          }
          if (paused) {
            if (controlsIdleTimer) clearTimeout(controlsIdleTimer);
            el.monitorViewport.classList.add('is-controls-visible');
            el.monitorViewport.classList.remove('is-cursor-hidden');
          } else {
            showControls();
          }
        };
        videoEl.addEventListener('play', syncPlayIcons);
        videoEl.addEventListener('pause', () => {
          syncPlayIcons();
          flushActiveVodProgress();
        });

        let spriteData = null;
        loadVodSprites(vod.vod_id).then((manifest) => {
          if (nonce === chatRenderNonce) {
            spriteData = manifest;
          }
        });

        const updateTimelineProgressUi = () => {
          if (nonce !== chatRenderNonce) return;
          const dur = getEffectiveDur();
          const cur = Number(videoEl.currentTime) || 0;
          const pct = dur > 0 ? Math.min(100, Math.max(0, (cur / dur) * 100)) : 0;
          if (tlFill) tlFill.style.width = `${pct}%`;
          if (tlThumb) tlThumb.style.left = `${pct}%`;
          if (tlIntro && introEndSec > 5 && dur > introEndSec) {
            tlIntro.style.left = `${((introEndSec / dur) * 100).toFixed(2)}%`;
          }
          if (timeLabel) {
            timeLabel.textContent = `${formatTimecode(cur)} / ${formatTimecode(dur)}`;
          }
          if (tlBuf && dur > 0 && videoEl.buffered && videoEl.buffered.length > 0) {
            try {
              const bufEnd = videoEl.buffered.end(videoEl.buffered.length - 1);
              tlBuf.style.width = `${Math.min(100, (bufEnd / dur) * 100)}%`;
            } catch (_) {}
          }
        };

        const updatePreviewAtClientX = (clientX) => {
          if (!tlWrap || !previewCard) return 0;
          const rect = tlWrap.getBoundingClientRect();
          if (rect.width <= 0) return 0;
          const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
          const dur = getEffectiveDur();
          const targetSec = ratio * dur;

          if (tlHover) tlHover.style.width = `${(ratio * 100).toFixed(2)}%`;
          const cardHalf = spriteData ? 86 : 42;
          const clampedX = Math.min(rect.width - cardHalf, Math.max(cardHalf, ratio * rect.width));
          previewCard.style.left = `${clampedX}px`;
          previewCard.hidden = dur <= 0;

          if (previewTime) {
            const suffix = introEndSec > 5 && targetSec < introEndSec ? ' Â· Intro' : '';
            previewTime.textContent = `${formatTimecode(targetSec)}${suffix}`;
          }

          if (previewThumb) {
            if (spriteData && Array.isArray(spriteData.sheets) && spriteData.sheets.length > 0) {
              const interval = Number(spriteData.interval_sec) || 20;
              const tw = Number(spriteData.thumb_w) || 160;
              const th = Number(spriteData.thumb_h) || 90;
              const cols = Number(spriteData.cols) || 10;
              const rows = Number(spriteData.rows) || 10;
              const perSheet = cols * rows;
              const frameIdx = Math.max(0, Math.floor(targetSec / interval));
              const sheetIdx = Math.min(spriteData.sheets.length - 1, Math.floor(frameIdx / perSheet));
              const localIdx = frameIdx % perSheet;
              const col = localIdx % cols;
              const row = Math.floor(localIdx / cols);
              previewThumb.hidden = false;
              previewThumb.style.width = `${tw}px`;
              previewThumb.style.height = `${th}px`;
              previewThumb.style.backgroundImage = `url("${spriteData.sheets[sheetIdx]}")`;
              previewThumb.style.backgroundSize = `${cols * tw}px ${rows * th}px`;
              previewThumb.style.backgroundPosition = `-${col * tw}px -${row * th}px`;
            } else {
              previewThumb.hidden = true;
            }
          }
          return targetSec;
        };

        if (tlWrap) {
          tlWrap.addEventListener('mousemove', (e) => {
            updatePreviewAtClientX(e.clientX);
          });
          tlWrap.addEventListener('mouseleave', () => {
            if (!isScrubbing && previewCard) previewCard.hidden = true;
          });
          tlWrap.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            isScrubbing = true;
            tlWrap.classList.add('is-scrubbing');
            try { tlWrap.setPointerCapture(e.pointerId); } catch (_) {}
            const sec = updatePreviewAtClientX(e.clientX);
            try { videoEl.currentTime = sec; } catch (_) {}
            updateTimelineProgressUi();
          });
          tlWrap.addEventListener('pointermove', (e) => {
            if (!isScrubbing) return;
            const sec = updatePreviewAtClientX(e.clientX);
            try { videoEl.currentTime = sec; } catch (_) {}
            updateTimelineProgressUi();
          });
          const endScrub = (e) => {
            if (!isScrubbing) return;
            isScrubbing = false;
            tlWrap.classList.remove('is-scrubbing');
            try { tlWrap.releasePointerCapture(e.pointerId); } catch (_) {}
            if (previewCard) previewCard.hidden = true;
            renderChatAtTime(state.chatPartStartSec + (Number(videoEl.currentTime) || 0));
            flushActiveVodProgress();
            showControls();
          };
          tlWrap.addEventListener('pointerup', endScrub);
          tlWrap.addEventListener('pointercancel', endScrub);
        }

        let resumeApplied = false;
        videoEl.addEventListener('loadedmetadata', () => {
          if (nonce !== chatRenderNonce) return;
          if (!resumeApplied && explicitSeekSec !== null && explicitSeekSec > 0) {
            resumeApplied = true;
            const dur = getEffectiveDur();
            if (!dur || explicitSeekSec < dur - 5) {
              try {
                if (Math.abs((Number(videoEl.currentTime) || 0) - explicitSeekSec) > 2) {
                  videoEl.currentTime = explicitSeekSec;
                }
              } catch (_) {}
              renderChatAtTime(state.chatPartStartSec + explicitSeekSec);
              const p = videoEl.play();
              if (p && typeof p.catch === 'function') p.catch(() => {});
            }
          } else if (!resumeApplied && resumeSec >= 8) {
            resumeApplied = true;
            const dur = getEffectiveDur();
            if (!dur || resumeSec < dur - 35) {
              try {
                if (Math.abs((Number(videoEl.currentTime) || 0) - resumeSec) > 2) {
                  videoEl.currentTime = resumeSec;
                }
              } catch (_) {}
            }
          }
          updateTimelineProgressUi();
        });

        if (resumeBanner) {
          const hideBannerTimer = setTimeout(() => {
            if (resumeBanner) resumeBanner.hidden = true;
          }, 6500);
          if (resumeResetBtn) {
            resumeResetBtn.addEventListener('click', (e) => {
              e.stopPropagation();
              clearTimeout(hideBannerTimer);
              resumeBanner.hidden = true;
              clearSavedPlayback(vod.vod_id);
              try { videoEl.currentTime = 0; } catch (_) {}
              updateTimelineProgressUi();
              renderChatAtTime(state.chatPartStartSec);
            });
          }
        }

        let lastSaveMs = 0;
        videoEl.addEventListener('timeupdate', () => {
          if (nonce !== chatRenderNonce) return;
          updateTimelineProgressUi();
          const nowMs = Date.now();
          if (nowMs - lastSaveMs >= 2000) {
            lastSaveMs = nowMs;
            savePlaybackPosition(vod.vod_id, videoEl.currentTime, getEffectiveDur(), 0);
          }
        });
        videoEl.addEventListener('progress', updateTimelineProgressUi);
        videoEl.addEventListener('seeked', () => {
          if (nonce !== chatRenderNonce) return;
          updateTimelineProgressUi();
          savePlaybackPosition(vod.vod_id, videoEl.currentTime, getEffectiveDur(), 0);
        });
        videoEl.addEventListener('ended', () => {
          syncPlayIcons();
          clearSavedPlayback(vod.vod_id);
        });

        if (skipBtn && introEndSec > 5) {
          const syncSkipVisibility = () => {
            if (nonce !== chatRenderNonce) return;
            const cur = Number(videoEl.currentTime) || 0;
            skipBtn.hidden = cur >= (introEndSec - 1.5);
          };
          videoEl.addEventListener('loadedmetadata', syncSkipVisibility);
          videoEl.addEventListener('timeupdate', syncSkipVisibility);
          videoEl.addEventListener('seeked', syncSkipVisibility);
          skipBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (resumeBanner) resumeBanner.hidden = true;
            try {
              videoEl.currentTime = introEndSec;
              skipBtn.hidden = true;
              const p = videoEl.play();
              if (p && typeof p.catch === 'function') p.catch(() => {});
            } catch (_) {}
            updateTimelineProgressUi();
            renderChatAtTime(state.chatPartStartSec + introEndSec);
            flushActiveVodProgress();
          });
        }

        initChatForHlsPlayer(vod, videoEl, nonce);
      }
      return;
    }

    if (activePart && activePart.state === 'ready' && activePart.youtube_id) {
      const ytId = encodeURIComponent(activePart.youtube_id);
      const origin = encodeURIComponent(window.location.origin);
      const iframeId = `yt-player-${nonce}`;
      const explicitTs =
        opts && Number.isFinite(opts.timestampSec) && opts.timestampSec >= 0
          ? opts.timestampSec
          : null;
      const saved = getSavedPlayback(vod.vod_id);
      const localStartSec =
        explicitTs !== null
          ? Math.max(0, Math.floor(explicitTs - (Number(activePart.start_sec) || 0)))
          : opts && opts.explicitPart
            ? 0
            : saved && Number(saved.part || 0) === Number(partIndex || 0) && Number(saved.t) >= 8
              ? Math.floor(Number(saved.t))
              : 0;
      const shouldAutoplay = Boolean((opts && opts.userInitiated) || explicitTs !== null);
      const extraParams =
        `&playsinline=1` +
        (localStartSec > 0 ? `&start=${localStartSec}` : '') +
        (shouldAutoplay ? `&autoplay=1` : '');
      const embedUrl = `https://www.youtube-nocookie.com/embed/${ytId}?rel=0&modestbranding=1&enablejsapi=1&origin=${origin}${extraParams}`;
      const partLabel = isMultiPart ? ` (Part ${partIndex + 1})` : '';
      el.monitorViewport.innerHTML = `
        <iframe
          id="${iframeId}"
          class="monitor-iframe"
          src="${embedUrl}"
          title="${escapeHtml((vod.title || 'Stream VOD') + partLabel)}"
          allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share"
          allowfullscreen
          referrerpolicy="strict-origin-when-cross-origin"
        ></iframe>
        <div class="player-skip-toast" aria-hidden="true"></div>
      `;
      initChatForActivePlayer(
        vod,
        activePart,
        iframeId,
        nonce,
        opts && Number.isFinite(opts.timestampSec) ? opts.timestampSec : null
      );
      return;
    }

    state.chatComments = null;
    updateChatToggleUi();

    let badgeText = 'Pending Unlisted';
    let badgeMod = '';
    let heading = 'Awaiting Unlisted Visibility';
    let copy = 'Uploaded to YouTube and waiting to be switched from Private to Unlisted.';

    if (!activePart || activePart.state === 'pending' || activePart.state === 'uploading') {
      badgeText = 'Processing';
      heading = 'Uploading Stream';
      copy = 'This stream is currently downloading, splitting, or uploading to YouTube.';
    } else if (activePart.state === 'quota_deferred') {
      badgeText = 'Queued';
      heading = 'Queued for Next Upload Window';
      copy = 'Scheduled to upload automatically once the daily YouTube API quota resets.';
    } else if (activePart.state === 'failed') {
      badgeText = 'Unavailable';
      badgeMod = ' vault-badge--error';
      heading = 'Playback Unavailable';
      copy = 'This part encountered an upload error.';
    }

    el.monitorViewport.innerHTML = `
      <div class="vault-slate" data-vod-id="${escapeHtml(vod.vod_id)}">
        <div class="vault-slate-frame">
          <span class="vault-badge${badgeMod}">${escapeHtml(badgeText)}</span>
          <h3 class="vault-title">${escapeHtml(heading)}</h3>
          <p class="vault-copy">${escapeHtml(copy)}</p>
          <div class="vault-progress" hidden>
            <div class="vault-progress-meta">
              <span class="vault-progress-left"></span>
              <span class="vault-progress-right"></span>
            </div>
            <div class="vault-progress-track">
              <div class="vod-card-progress-fill" style="width: 0%"></div>
            </div>
          </div>
        </div>
      </div>
    `;
    applyProgressToDom();
  }

  /* ------------------------------------------------------------------------
     Catalog Views (Grid & List)
     ------------------------------------------------------------------------ */

  function renderCatalogViews() {
    const list = state.filteredVods;

    if (state.vods.length === 0) {
      el.catalogGrid.hidden = true;
      el.catalogTableWrap.hidden = true;
      el.catalogState.hidden = false;
      el.catalogState.innerHTML = `
        <p class="state-slate-title">No streams archived yet</p>
        <p class="state-slate-copy">Completed broadcasts for ${escapeHtml(el.body.dataset.channel || 'the channel')} will appear here automatically.</p>
      `;
      return;
    }

    if (list.length === 0) {
      el.catalogGrid.hidden = true;
      el.catalogTableWrap.hidden = true;
      el.catalogState.hidden = false;
      el.catalogState.innerHTML = `
        <p class="state-slate-title">No matching streams</p>
        <p class="state-slate-copy">Try clearing your search or filters.</p>
        <button type="button" id="reset-filters-btn" class="btn-subtle">Reset Filters</button>
      `;
      const resetBtn = document.getElementById('reset-filters-btn');
      if (resetBtn) {
        resetBtn.addEventListener('click', resetFilters);
      }
      return;
    }

    el.catalogState.hidden = true;

    if (state.viewMode === 'table') {
      el.catalogGrid.hidden = true;
      el.catalogTableWrap.hidden = false;
      renderTable(list);
    } else {
      el.catalogTableWrap.hidden = true;
      el.catalogGrid.hidden = false;
      renderGrid(list);
    }
  }

  function renderGrid(list) {
    el.catalogGrid.innerHTML = '';

    list.forEach((vod) => {
      const parts = getParts(vod);
      const avail = getVodAvailability(vod);
      const isSelected = String(vod.vod_id) === String(state.activeVodId);
      const isMulti = parts.length > 1;
      const thumbSrc = vod.thumbnail_file ? `/thumbs/${encodeURIComponent(vod.thumbnail_file)}` : '';

      const card = document.createElement('article');
      card.className = `vod-card${isSelected ? ' is-selected' : ''}`;
      card.dataset.vodId = String(vod.vod_id);
      card.tabIndex = 0;
      card.setAttribute('role', 'button');
      card.setAttribute('aria-label', vod.title || `Stream ${vod.vod_id}`);

      let topBadge = '';
      if (isSelected) {
        topBadge = '<span class="vod-badge vod-badge--playing">Playing</span>';
      } else if (avail.kind !== 'ready') {
        topBadge = `<span class="vod-badge vod-badge--pending">${escapeHtml(avail.label)}</span>`;
      }



      const activeReadyPart =
        (isSelected && parts[state.activePartIndex] && parts[state.activePartIndex].state === 'ready' && parts[state.activePartIndex].youtube_id
          ? parts[state.activePartIndex]
          : parts.find((p) => p.state === 'ready' && p.youtube_id)) || null;
      const ytVodUrl = activeReadyPart
        ? activeReadyPart.youtube_url || `https://www.youtube.com/watch?v=${encodeURIComponent(activeReadyPart.youtube_id)}`
        : '';
      const linkBtns = [];
      if (ytVodUrl) {
        const ytIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>';
        if (isMulti) {
          // Hover menu with one YouTube link per part. The menu opens upward
          // because .vod-card has overflow:hidden (a downward menu would be
          // clipped at the card's bottom edge).
          const menuItems = parts.map((p, pIdx) => {
            const pUrl = p.youtube_url || (p.youtube_id ? `https://www.youtube.com/watch?v=${encodeURIComponent(p.youtube_id)}` : '');
            const isReady = p.state === 'ready' && Boolean(pUrl);
            return isReady
              ? `<a class="vod-yt-menu-item" href="${escapeHtml(pUrl)}" target="_blank" rel="noopener noreferrer"><span>Part ${pIdx + 1}</span><span class="vod-yt-menu-item-arrow" aria-hidden="true">↗</span></a>`
              : `<span class="vod-yt-menu-item is-pending">Part ${pIdx + 1}</span>`;
          }).join('');
          linkBtns.push(
            `<div class="vod-yt-menu-wrap"><a class="vod-card-link vod-card-link--yt" href="${escapeHtml(ytVodUrl)}" target="_blank" rel="noopener noreferrer">${ytIcon}YouTube VOD<span class="vod-yt-menu-caret" aria-hidden="true">▾</span></a><div class="vod-yt-menu" role="menu" aria-label="YouTube parts">${menuItems}</div></div>`
          );
        } else {
          linkBtns.push(
            `<a class="vod-card-link vod-card-link--yt" href="${escapeHtml(ytVodUrl)}" target="_blank" rel="noopener noreferrer">${ytIcon}YouTube VOD</a>`
          );
        }
      }
      if (vod.twitch_url) {
        linkBtns.push(
          `<a class="vod-card-link vod-card-link--twitch" href="${escapeHtml(vod.twitch_url)}" target="_blank" rel="noopener noreferrer"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M4.265 3 3 6.236v13.223h4.502V21l2.531.85 2.392-2.391h3.658l4.923-4.924V3H4.265zm15.052 10.691-2.813 2.814h-4.502l-2.391 2.391v-2.391H5.813V4.688h13.504v9.003zm-2.812-5.767v4.923h-1.688V7.924h1.688zm-4.502 0v4.923h-1.688V7.924h1.688z"/></svg>Twitch VOD</a>`
        );
      }
      if (state.isAdmin) {
        linkBtns.push(
          `<button type="button" class="vod-card-link vod-card-link--delete js-card-delete-btn" title="Delete this stream"><svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M6 7h12v13a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V7zm3-4h6l1 2h4v2H4V5h4l1-2z"/></svg>Delete</button>`
        );
      }
      const cardLinksHtml = linkBtns.length ? `<div class="vod-card-links">${linkBtns.join('')}</div>` : '';

      card.innerHTML = `
        <div class="vod-thumb-wrap">
          ${
            thumbSrc
              ? `<img class="vod-thumb" src="${thumbSrc}" alt="" loading="lazy">`
              : '<div class="vod-thumb-fallback">No preview</div>'
          }
          ${topBadge}
          ${(() => {
            const sv = getSavedPlayback(vod.vod_id);
            if (!sv) return '';
            const totalDur = Number(vod.duration_sec) || Number(sv.dur) || 0;
            const pct = totalDur > 0 ? Math.min(98, Math.max(2, (sv.t / totalDur) * 100)) : 0;
            return `<span class="vod-card-resume-pill">Resume ${formatTimecode(sv.t)}</span>` +
              (pct > 0 ? `<div class="vod-card-resume-track"><div class="vod-card-resume-fill" style="width:${pct.toFixed(1)}%"></div></div>` : '');
          })()}
          <span class="vod-duration">${formatTimecode(vod.duration_sec)}</span>
          <div class="vod-card-progress" hidden>
            <span class="vod-card-progress-pill">
              <span class="vod-card-progress-dot" aria-hidden="true"></span>
              <span class="vod-card-progress-text"></span>
            </span>
            <div class="vod-card-progress-track">
              <div class="vod-card-progress-fill" style="width: 0%"></div>
            </div>
          </div>
        </div>
        <div class="vod-body">
          <h3 class="vod-title">${escapeHtml(vod.title || `Stream ${vod.vod_id}`)}</h3>
          <p class="vod-date-sub">Streamed ${escapeHtml(formatDateShort(vod.uploaded_at))}</p>
          <div class="vod-meta">
            ${(() => {
              const chs = getVodSiteChapters(vod);
              if (chs.length) {
                return `<div class="vod-chapters" role="group" aria-label="Stream categories">${chs
                  .map((ch) => {
                    const target = resolveVodChapterTarget(vod, ch.startSec);
                    const dispTs = formatChapterTs(target.displaySec);
                    const tip =
                      !shouldUseHls(vod) && target.partCount > 1
                        ? `Jump to ${ch.title} (Part ${target.partIdx + 1} at ${formatChapterTs(target.localSec)})`
                        : `Jump to ${ch.title} at ${dispTs}`;
                    return `<button type="button" class="vod-chapter-chip" data-seek-sec="${target.seekSec}" title="${escapeHtml(tip)}"><span class="vod-chapter-chip-name">${escapeHtml(ch.title)}</span><span class="vod-chapter-chip-ts">${dispTs}</span></button>`;
                  })
                  .join('')}</div>`;
              }
              return `<span class="vod-game">${escapeHtml(vod.game || 'Stream')}</span>`;
            })()}
          </div>
          ${cardLinksHtml}
        </div>
      `;

      const img = card.querySelector('.vod-thumb');
      if (img) {
        img.addEventListener('error', () => {
          const fallback = document.createElement('div');
          fallback.className = 'vod-thumb-fallback';
          fallback.textContent = 'No preview';
          img.replaceWith(fallback);
        });
      }

      card.querySelectorAll('.vod-part-chip').forEach((chip) => {
        chip.addEventListener('click', (e) => {
          e.stopPropagation();
          const idx = parseInt(chip.dataset.partIdx || '0', 10) || 0;
          selectVod(vod.vod_id, idx, { scrollToDeck: true, userInitiated: true, explicitPart: true });
        });
      });

      card.querySelectorAll('.vod-chapter-chip').forEach((chip) => {
        chip.addEventListener('click', (e) => {
          e.stopPropagation();
          const seekSec = parseFloat(chip.dataset.seekSec || '0') || 0;
          jumpToVodTimestamp(vod.vod_id, seekSec);
        });
      });

      card.querySelectorAll('.vod-card-link, .vod-yt-menu-item').forEach((link) => {
        link.addEventListener('click', (e) => e.stopPropagation());
      });
      const dlCardBtn = card.querySelector('.js-open-vod-dl');
      if (dlCardBtn) {
        dlCardBtn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          openVodDownloadModal(vod);
        });
      }
      const delBtn = card.querySelector('.js-card-delete-btn');
      if (delBtn) {
        delBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          openDeleteVodModal(vod);
        });
      }

      const activate = () => selectVod(vod.vod_id, 0, { scrollToDeck: true, userInitiated: true });
      card.addEventListener('click', activate);
      card.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          activate();
        }
      });

      el.catalogGrid.appendChild(card);
    });
    applyProgressToDom();
  }

  function renderTable(list) {
    el.catalogTableBody.innerHTML = '';

    list.forEach((vod) => {
      const avail = getVodAvailability(vod);
      const isSelected = String(vod.vod_id) === String(state.activeVodId);
      const tr = document.createElement('tr');
      if (isSelected) tr.className = 'is-selected';
      tr.tabIndex = 0;

      tr.innerHTML = `
        <td class="mono-num">${escapeHtml(formatDateShort(vod.uploaded_at))}</td>
        <td>${escapeHtml(vod.title || `Stream ${vod.vod_id}`)}</td>
        <td>${escapeHtml(vod.game || 'Stream')}</td>
        <td class="mono-num num-col">${formatTimecode(vod.duration_sec)}</td>
        <td><span class="status-dot status-dot--${avail.kind}">${escapeHtml(avail.label)}</span></td>
      `;

      const activate = () => selectVod(vod.vod_id, 0, { scrollToDeck: true, userInitiated: true });
      tr.addEventListener('click', activate);
      tr.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          activate();
        }
      });

      el.catalogTableBody.appendChild(tr);
    });
  }

  function resetFilters() {
    state.search = '';
    state.monthFilter = defaultMonthKey();
    state.category = '';
    state.statusFilter = 'all';
    el.searchInput.value = '';
    if (el.monthFilter) el.monthFilter.value = state.monthFilter;
    el.categoryFilter.value = '';
    el.statusFilter.value = 'all';
    applyFiltersAndRender();
  }

  /* ------------------------------------------------------------------------
     Events & Initialization
     ------------------------------------------------------------------------ */

  function bindEvents() {
    // Show the floating playlists panel only once the viewer has
    // scrolled down to the VOD section (its top reaches the upper
    // part of the viewport), and hide it again above/below it. A
    // plain intersection check would fire immediately on load
    // because the tall section already peeks into the viewport.
    const catalogSectionEl = document.querySelector('.catalog-section');
    if (catalogSectionEl) {
      let ytPanelScrollRaf = null;
      const scheduleYtPanelVisibility = () => {
        if (ytPanelScrollRaf) return;
        ytPanelScrollRaf = requestAnimationFrame(() => {
          ytPanelScrollRaf = null;
          updateYouTubePlaylistsPanelVisibility();
        });
      };
      window.addEventListener('scroll', scheduleYtPanelVisibility, { passive: true });
      window.addEventListener('resize', scheduleYtPanelVisibility);
      window.addEventListener('load', scheduleYtPanelVisibility);
      updateYouTubePlaylistsPanelVisibility();
    }

    el.searchInput.addEventListener('input', (e) => {
      state.search = e.target.value;
      applyFiltersAndRender();
    });

    if (el.monthFilter) {
      el.monthFilter.addEventListener('change', (e) => {
        state.monthFilter = e.target.value;
        applyFiltersAndRender();
      });
    }

    el.categoryFilter.addEventListener('change', (e) => {
      state.category = e.target.value;
      applyFiltersAndRender();
    });

    el.statusFilter.addEventListener('change', (e) => {
      state.statusFilter = e.target.value;
      applyFiltersAndRender();
    });

    el.sortSelect.addEventListener('change', (e) => {
      state.sort = e.target.value;
      applyFiltersAndRender();
    });

    el.viewGridBtn.addEventListener('click', () => {
      state.viewMode = 'grid';
      el.viewGridBtn.classList.add('is-active');
      el.viewGridBtn.setAttribute('aria-pressed', 'true');
      el.viewTableBtn.classList.remove('is-active');
      el.viewTableBtn.setAttribute('aria-pressed', 'false');
      renderCatalogViews();
    });

    el.viewTableBtn.addEventListener('click', () => {
      state.viewMode = 'table';
      el.viewTableBtn.classList.add('is-active');
      el.viewTableBtn.setAttribute('aria-pressed', 'true');
      el.viewGridBtn.classList.remove('is-active');
      el.viewGridBtn.setAttribute('aria-pressed', 'false');
      renderCatalogViews();
    });

    if (el.chatToggleBtn) {
      el.chatToggleBtn.addEventListener('click', () => {
        if (state.isWatchingLive) {
          state.chatMode = state.chatMode === 'off' ? 'side' : 'off';
          try { localStorage.setItem('vods_chat_mode', state.chatMode); } catch (_) {}
          updateChatToggleUi();
          return;
        }
        state.chatMode = state.chatMode === 'off' ? 'side' : 'off';
        try { localStorage.setItem('vods_chat_mode', state.chatMode); } catch (_) {}
        state.chatLastIdx = -2;
        updateChatToggleUi();
        if (state.chatMode !== 'off') {
          let t = state.chatPartStartSec;
          if (ytPlayer && typeof ytPlayer.getCurrentTime === 'function') {
            try { t = state.chatPartStartSec + (Number(ytPlayer.getCurrentTime()) || 0); } catch (_) {}
          }
          renderChatAtTime(t);
        }
      });
    }

    el.copyLinkBtn.addEventListener('click', async () => {
      const url = (!state.isWatchingLive && state.activeVodId)
        ? `${window.location.origin}/vod/${encodeURIComponent(state.activeVodId)}`
        : window.location.origin + '/';
      try {
        await navigator.clipboard.writeText(url);
        el.copyLinkBtn.textContent = 'Copied';
      } catch (_) {
        el.copyLinkBtn.textContent = 'Link Ready';
      }
      setTimeout(() => {
        el.copyLinkBtn.textContent = 'Share Link';
      }, 1500);
    });

    if (el.copyTimestampBtn) {
      el.copyTimestampBtn.addEventListener('click', async () => {
        const copied = await copyCurrentTimestampLink();
        el.copyTimestampBtn.textContent = copied ? 'Copied' : 'Link Ready';
        setTimeout(() => {
          el.copyTimestampBtn.textContent = 'Copy Timestamp';
        }, 1500);
      });
    }

    document.addEventListener('keydown', (e) => {
      const tag = document.activeElement && document.activeElement.tagName;
      const inInput = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';

      if (e.key === '/' && !inInput && !e.metaKey && !e.ctrlKey) {
        e.preventDefault();
        el.searchInput.focus();
        return;
      }

      const activeTag = document.activeElement ? document.activeElement.tagName : '';
      const onInteractiveBtn = activeTag === 'BUTTON' || activeTag === 'A' || activeTag === 'SELECT';
      if (!inInput && !state.isWatchingLive && state.activeVodId && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (e.key === 'j' || e.key === 'J' || e.key === 'ArrowLeft') {
          e.preventDefault();
          e.stopPropagation();
          skipActiveVodBy(-10);
        } else if (e.key === 'l' || e.key === 'L' || e.key === 'ArrowRight') {
          e.preventDefault();
          e.stopPropagation();
          skipActiveVodBy(30);
        } else if (e.key === 'c' || e.key === 'C') {
          e.preventDefault();
          copyCurrentTimestampLink();
        } else if ((e.key === 'k' || e.key === 'K' || (e.key === ' ' && !onInteractiveBtn)) && activeVideoEl) {
          e.preventDefault();
          if (activeVideoEl.paused) {
            const p = activeVideoEl.play();
            if (p && typeof p.catch === 'function') p.catch(() => {});
          } else {
            activeVideoEl.pause();
          }
        } else if ((e.key === 'm' || e.key === 'M') && activeVideoEl) {
          e.preventDefault();
          activeVideoEl.muted = !activeVideoEl.muted;
        } else if ((e.key === 'f' || e.key === 'F') && activeVideoEl) {
          e.preventDefault();
          try {
            if (document.fullscreenElement) document.exitFullscreen();
            else if (el.monitorViewport.requestFullscreen) el.monitorViewport.requestFullscreen();
          } catch (_) {}
        }
      }
    });

    window.addEventListener('pagehide', flushActiveVodProgress);
    window.addEventListener('beforeunload', flushActiveVodProgress);
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') flushActiveVodProgress();
    });

    window.addEventListener('popstate', () => {
      const route = parseInitialRoute();
      if (route.vodId) {
        selectVod(route.vodId, route.partIndex, {
          skipUrlSync: true,
          explicitPart: route.partIndex > 0,
          timestampSec: route.timestampSec,
        });
      }
    });
  }

  async function loadCatalog() {
    try {
      const resp = await fetch('/api/catalog', {
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }
      const data = await resp.json();
      state.catalog = data;
      state.vods = Array.isArray(data.vods) ? data.vods : [];

      renderStats();
      populateCategoryFilter();
      populateMonthFilter();
      await loadYouTubePlaylists();
      applyFiltersAndRender();

      const route = parseInitialRoute();
      if (route.vodId && state.vods.some((v) => String(v.vod_id) === String(route.vodId))) {
        selectVod(route.vodId, route.partIndex, {
          replaceUrl: true,
          explicitPart: route.partIndex > 0,
          timestampSec: route.timestampSec,
        });
      } else if (!state.isWatchingLive && state.filteredVods.length > 0) {
        selectVod(state.filteredVods[0].vod_id, 0, { skipUrlSync: true });
      } else if (!state.isWatchingLive) {
        el.deckSection.hidden = true;
      }
      updateYouTubePlaylistsPanelVisibility();
    } catch (err) {
      el.catalogState.hidden = false;
      el.catalogState.innerHTML = `
        <p class="state-slate-title">Unable to load streams</p>
        <p class="state-slate-copy">${escapeHtml(err.message)}</p>
      `;
    }
  }

  /* ------------------------------------------------------------------------
     On-Card Live Pipeline Progress & Speed Tracker
     ------------------------------------------------------------------------ */

  let activeProgress = null;
  let wasProgressActive = false;

  function formatBytes(bytes) {
    const b = Number(bytes) || 0;
    if (b >= 1024 ** 3) return `${(b / (1024 ** 3)).toFixed(1)} GB`;
    if (b >= 1024 ** 2) return `${(b / (1024 ** 2)).toFixed(0)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
    return `${b} B`;
  }

  function formatSpeed(bps) {
    const v = Number(bps) || 0;
    if (v <= 0) return '';
    if (v >= 1024 ** 2) return `${(v / (1024 ** 2)).toFixed(1)} MB/s`;
    return `${(v / 1024).toFixed(0)} KB/s`;
  }

  function shortStageLabel(p) {
    const st = String(p.stage || '');
    if (st === 'downloading_chat') return 'Chat';
    if (st === 'downloading_video' || st === 'downloading') return 'Downloading';
    if (st === 'recording_live') return 'Processing';
    if (st === 'uploading_r2') return 'R2 HLS';
    if (st === 'detecting_intro') return 'Intro Scan';
    if (st === 'generating_sprites') return 'Previews';
    if (st === 'splitting') return 'Splitting';
    if (st === 'muting_copyright') return 'Muting Claims';
    if (st === 'uploading') {
      const m = String(p.detail || '').match(/Part\s+\d+\/\d+/i);
      return m ? `Up ${m[0].replace(/^Part\s+/i, "")}` : 'Uploading';
    }
    return 'Processing';
  }

  function applyProgressToDom() {
    const p = activeProgress;
    const targetId = p && p.active && p.vod_id ? String(p.vod_id) : null;

    if (el.catalogGrid) {
      const existingSynthetic = el.catalogGrid.querySelector('.vod-card--synthetic');
      const hasRealCard = targetId
        ? Boolean(el.catalogGrid.querySelector(`.vod-card:not(.vod-card--synthetic)[data-vod-id="${CSS.escape(targetId)}"]`))
        : false;

      if (targetId && !hasRealCard) {
        if (!existingSynthetic || existingSynthetic.dataset.vodId !== targetId) {
          if (existingSynthetic) existingSynthetic.remove();
          const synth = document.createElement('article');
          synth.className = 'vod-card vod-card--synthetic has-active-progress';
          synth.dataset.vodId = targetId;
          const isLiveRec = String(p.stage || '') === 'recording_live';
          const synthDetail = isLiveRec ? 'Processing' : (p.detail || 'Processing');
          synth.innerHTML = `
            <div class="vod-thumb-wrap">
              <div class="vod-thumb-fallback">Processing</div>
              <span class="vod-badge vod-badge--pending">Processing</span>
              <div class="vod-card-progress">
                <span class="vod-card-progress-pill">
                  <span class="vod-card-progress-dot" aria-hidden="true"></span>
                  <span class="vod-card-progress-text"></span>
                </span>
                <div class="vod-card-progress-track">
                  <div class="vod-card-progress-fill is-indeterminate" style="width: 0%"></div>
                </div>
              </div>
            </div>
            <div class="vod-body">
              <h3 class="vod-title">${escapeHtml(p.title || 'Live Stream')}</h3>
              <p class="vod-date-sub">${escapeHtml(synthDetail)}</p>
            </div>
          `;
          el.catalogGrid.hidden = false;
          el.catalogState.hidden = true;
          el.catalogGrid.prepend(synth);
        }
      } else if (existingSynthetic) {
        existingSynthetic.remove();
      }
    }

    const cards = el.catalogGrid ? el.catalogGrid.querySelectorAll('.vod-card') : [];
    cards.forEach((card) => {
      const wrap = card.querySelector('.vod-card-progress');
      if (!wrap) return;

      if (!targetId || card.dataset.vodId !== targetId) {
        wrap.hidden = true;
        card.classList.remove('has-active-progress');
        return;
      }

      wrap.hidden = false;
      card.classList.add('has-active-progress');

      const textEl = wrap.querySelector('.vod-card-progress-text');
      const fillEl = wrap.querySelector('.vod-card-progress-fill');
      const hasPct = typeof p.percent === 'number' && Number.isFinite(p.percent);
      const clamped = hasPct ? Math.max(0, Math.min(100, p.percent)) : null;

      const bits = [shortStageLabel(p)];
      if (clamped !== null) bits.push(`${clamped.toFixed(0)}%`);
      const spd = formatSpeed(p.speed_bps);
      if (spd) {
        bits.push(spd);
      } else if (p.bytes_done) {
        bits.push(formatBytes(p.bytes_done));
      }

      if (textEl) textEl.textContent = bits.join(' · ');
      if (fillEl) {
        if (clamped !== null) {
          fillEl.classList.remove('is-indeterminate');
          fillEl.style.width = `${clamped}%`;
        } else {
          fillEl.classList.add('is-indeterminate');
        }
      }
    });

    // Also update active player placeholder if user has this processing VOD selected
    const slate = el.monitorViewport ? el.monitorViewport.querySelector('.vault-slate') : null;
    if (slate) {
      const vp = slate.querySelector('.vault-progress');
      if (vp) {
        if (!targetId || slate.dataset.vodId !== targetId) {
          vp.hidden = true;
        } else {
          vp.hidden = false;
          const leftEl = vp.querySelector('.vault-progress-left');
          const rightEl = vp.querySelector('.vault-progress-right');
          const fillEl = vp.querySelector('.vod-card-progress-fill');
          const hasPct = typeof p.percent === 'number' && Number.isFinite(p.percent);
          const clamped = hasPct ? Math.max(0, Math.min(100, p.percent)) : null;

          const rightBits = [];
          if (p.bytes_done) rightBits.push(formatBytes(p.bytes_done));
          const spd = formatSpeed(p.speed_bps);
          if (spd) rightBits.push(spd);
          if (clamped !== null) rightBits.push(`${clamped.toFixed(0)}%`);

          if (leftEl) leftEl.textContent = p.stage === 'recording_live' ? 'Processing' : (p.detail || shortStageLabel(p));
          if (rightEl) rightEl.textContent = rightBits.join(' · ');
          if (fillEl) {
            if (clamped !== null) {
              fillEl.classList.remove('is-indeterminate');
              fillEl.style.width = `${clamped}%`;
            } else {
              fillEl.classList.add('is-indeterminate');
            }
          }
        }
      }
    }
  }

  async function pollPipelineProgress() {
    try {
      const resp = await fetch('/api/progress', {
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const p = await resp.json();

      if (!p || !p.active) {
        activeProgress = null;
        applyProgressToDom();
        if (wasProgressActive) {
          wasProgressActive = false;
          loadCatalog();
        }
        return;
      }

      wasProgressActive = true;
      activeProgress = p;
      applyProgressToDom();
    } catch (_) {}
  }

  /* ------------------------------------------------------------------------
     Live on Twitch Indicator & Auto-Loaded Main Stream Embed
     ------------------------------------------------------------------------ */

  function getTwitchAuth() {
    try {
      const raw = localStorage.getItem('vods_twitch_auth');
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.token || !parsed.login) return null;
      if (parsed.expiresAt && Date.now() > parsed.expiresAt) {
        localStorage.removeItem('vods_twitch_auth');
        return null;
      }
      return parsed;
    } catch (_) {
      return null;
    }
  }

  function clearTwitchAuth() {
    try { localStorage.removeItem('vods_twitch_auth'); } catch (_) {}
  }

  let pendingDeleteVod = null;

  async function refreshAdminAccess() {
    const adminBadge = document.getElementById('twitch-admin-badge');
    const visitsBadge = document.getElementById('twitch-visits-badge');
    const auth = getTwitchAuth();
    let nextIsAdmin = false;
    let siteVisits = null;
    if (auth && auth.token) {
      try {
        const resp = await fetch('/api/admin/me', {
          headers: {
            Accept: 'application/json',
            Authorization: `Bearer ${auth.token}`,
          },
          cache: 'no-store',
        });
        if (resp.ok) {
          const data = await resp.json();
          nextIsAdmin = Boolean(data && data.is_admin);
          if (data && typeof data.site_visits === 'number' && Number.isFinite(data.site_visits)) {
            siteVisits = data.site_visits;
          }
        }
      } catch (_) {}
    }
    const changed = state.isAdmin !== nextIsAdmin;
    state.isAdmin = nextIsAdmin;
    if (adminBadge) adminBadge.hidden = !nextIsAdmin;
    if (visitsBadge) {
      if (siteVisits !== null) {
        const label = siteVisits === 1 ? 'visit' : 'visits';
        visitsBadge.innerHTML = `<strong>${escapeHtml(siteVisits.toLocaleString())}</strong> ${label}`;
        visitsBadge.hidden = false;
      } else {
        visitsBadge.hidden = true;
        visitsBadge.textContent = '';
      }
    }
    const logsRefBtn = document.getElementById('streamer-logs-refresh');
    if (logsRefBtn) logsRefBtn.hidden = !nextIsAdmin;
    if (changed) {
      renderCatalogViews();
      if (!state.isWatchingLive && state.activeVodId) {
        const currentVod = state.vods.find((v) => String(v.vod_id) === String(state.activeVodId));
        if (currentVod) renderDeck(currentVod, state.activePartIndex);
      }
    }
  }

  function updateHeaderAuthUi() {
    const loginBtn = document.getElementById('twitch-login-btn');
    const userPill = document.getElementById('twitch-user-pill');
    const userName = document.getElementById('twitch-user-name');
    const adminBadge = document.getElementById('twitch-admin-badge');
    if (!loginBtn && !userPill) return;

    const auth = getTwitchAuth();
    if (auth) {
      if (loginBtn) loginBtn.hidden = true;
      if (userPill) userPill.hidden = false;
      if (userName) userName.textContent = auth.login;
      refreshAdminAccess();
    } else {
      if (loginBtn) loginBtn.hidden = false;
      if (userPill) userPill.hidden = true;
      if (userName) userName.textContent = '';
      if (adminBadge) adminBadge.hidden = true;
      const visitsBadge = document.getElementById('twitch-visits-badge');
      if (visitsBadge) {
        visitsBadge.hidden = true;
        visitsBadge.textContent = '';
      }
      const logsRefBtn = document.getElementById('streamer-logs-refresh');
      if (logsRefBtn) logsRefBtn.hidden = true;
      if (state.isAdmin) {
        state.isAdmin = false;
        renderCatalogViews();
      }
    }
  }

  function closeDeleteVodModal() {
    const modal = document.getElementById('delete-vod-modal');
    const errEl = document.getElementById('delete-vod-modal-error');
    const confirmBtn = document.getElementById('delete-vod-confirm-btn');
    pendingDeleteVod = null;
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = '';
    }
    if (confirmBtn) {
      confirmBtn.disabled = false;
      confirmBtn.textContent = 'Delete Permanently';
    }
    if (modal) modal.hidden = true;
  }

  function openDeleteVodModal(vod) {
    if (!state.isAdmin || !vod) return;
    const modal = document.getElementById('delete-vod-modal');
    const descEl = document.getElementById('delete-vod-modal-desc');
    const errEl = document.getElementById('delete-vod-modal-error');
    const ytCheck = document.getElementById('delete-vod-yt-check');
    if (!modal) return;
    pendingDeleteVod = vod;
    if (descEl) {
      descEl.textContent = `"${vod.title || vod.vod_id}" will be permanently deleted from tenzinvods.com, Backblaze B2, and YouTube.`;
    }
    if (ytCheck) ytCheck.checked = true;
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = '';
    }
    modal.hidden = false;
  }

  async function executeDeleteVod() {
    if (!pendingDeleteVod) return;
    const auth = getTwitchAuth();
    const errEl = document.getElementById('delete-vod-modal-error');
    const confirmBtn = document.getElementById('delete-vod-confirm-btn');
    const ytCheck = document.getElementById('delete-vod-yt-check');
    if (!auth || !auth.token) {
      if (errEl) {
        errEl.textContent = 'Your Twitch session expired. Please log in again.';
        errEl.hidden = false;
      }
      return;
    }

    const vodId = String(pendingDeleteVod.vod_id);
    const deleteYoutube = true;
    if (confirmBtn) {
      confirmBtn.disabled = true;
      confirmBtn.textContent = 'Deleting…';
    }
    if (errEl) errEl.hidden = true;

    try {
      const resp = await fetch(`/api/admin/vods/${encodeURIComponent(vodId)}`, {
        method: 'DELETE',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
          Authorization: `Bearer ${auth.token}`,
        },
        body: JSON.stringify({ delete_youtube: deleteYoutube }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) {
        throw new Error(data.message || data.error || `Delete failed (${resp.status})`);
      }

      const wasWatchingThis = !state.isWatchingLive && String(state.activeVodId) === vodId;
      state.vods = state.vods.filter((v) => String(v.vod_id) !== vodId);
      chatCache.delete(vodId);
      closeDeleteVodModal();
      populateCategoryFilter();
      populateMonthFilter();
      applyFiltersAndRender();

      if (wasWatchingThis) {
        state.activeVodId = null;
        state.userSelectedVod = false;
        if (window.location.pathname.startsWith('/vod/')) {
          try { window.history.replaceState({}, '', '/'); } catch (_) {}
        }
        if (state.liveData && state.liveData.live) {
          selectLiveStream(state.liveData);
        } else if (state.vods.length > 0) {
          selectVod(state.vods[0].vod_id, 0);
        } else {
          destroyChatPlayer();
          el.deckSection.hidden = true;
        }
      }
    } catch (err) {
      if (errEl) {
        errEl.textContent = err && err.message ? err.message : 'Failed to delete stream.';
        errEl.hidden = false;
      }
      if (confirmBtn) {
        confirmBtn.disabled = false;
        confirmBtn.textContent = 'Delete Permanently';
      }
    }
  }

  function disconnectLiveChatWs() {
    if (liveChatReconnectTimer) {
      clearTimeout(liveChatReconnectTimer);
      liveChatReconnectTimer = null;
    }
    if (liveChatWs) {
      try {
        liveChatWs.onclose = null;
        liveChatWs.close();
      } catch (_) {}
      liveChatWs = null;
    }
  }

  function parseIrcTags(rawTagStr) {
    const tags = {};
    if (!rawTagStr) return tags;
    rawTagStr.split(';').forEach((pair) => {
      const eq = pair.indexOf('=');
      if (eq > 0) {
        tags[pair.slice(0, eq)] = pair.slice(eq + 1);
      }
    });
    return tags;
  }

  function renderLiveMessageWithEmotes(bodyText, twitchEmotesTag) {
    const chars = Array.from(bodyText);
    const ranges = [];
    if (twitchEmotesTag) {
      twitchEmotesTag.split('/').forEach((entry) => {
        const colon = entry.indexOf(':');
        if (colon <= 0) return;
        const emoteId = entry.slice(0, colon);
        const spans = entry.slice(colon + 1).split(',');
        spans.forEach((span) => {
          const [sStr, eStr] = span.split('-');
          const start = parseInt(sStr, 10);
          const end = parseInt(eStr, 10);
          if (Number.isFinite(start) && Number.isFinite(end) && end >= start) {
            ranges.push({ start, end, id: emoteId });
          }
        });
      });
    }
    ranges.sort((a, b) => a.start - b.start);

    const html = [];
    let cursor = 0;
    for (let i = 0; i < ranges.length; i += 1) {
      const r = ranges[i];
      if (r.start < cursor) continue;
      if (r.start > cursor) {
        html.push(renderTextWithThirdPartyEmotes(chars.slice(cursor, r.start).join('')));
      }
      const alt = escapeHtml(chars.slice(r.start, r.end + 1).join(''));
      const eid = encodeURIComponent(r.id);
      html.push(
        `<img class="chat-emote" src="https://static-cdn.jtvnw.net/emoticons/v2/${eid}/default/dark/1.0" alt="${alt}" title="${alt}" loading="lazy">`
      );
      cursor = r.end + 1;
    }
    if (cursor < chars.length) {
      html.push(renderTextWithThirdPartyEmotes(chars.slice(cursor).join('')));
    }
    return html.join('');
  }

  function appendLiveChatLine(displayName, rawColor, bodyHtml) {
    if (!el.chatSidebarList || !state.isWatchingLive) return;
    const empty = el.chatSidebarList.querySelector('.chat-sidebar-empty');
    if (empty) empty.remove();

    const nearBottom =
      el.chatSidebarList.scrollHeight - el.chatSidebarList.scrollTop - el.chatSidebarList.clientHeight < 60;

    const p = document.createElement('p');
    p.className = 'chat-msg';
    const color = pickChatColor(displayName, rawColor);
    p.innerHTML = `<span class="chat-user" style="color:${color}">${escapeHtml(displayName)}:</span><span class="chat-text">${bodyHtml}</span>`;
    el.chatSidebarList.appendChild(p);

    while (el.chatSidebarList.children.length > 150) {
      el.chatSidebarList.firstElementChild.remove();
    }
    if (nearBottom) {
      el.chatSidebarList.scrollTop = el.chatSidebarList.scrollHeight;
    }
  }

  function connectLiveChatWs(channelLogin) {
    disconnectLiveChatWs();
    if (!el.chatSidebarList) return;
    el.chatSidebarList.classList.remove('is-live-embed');
    el.chatSidebarList.innerHTML = '<div class="chat-sidebar-empty">Connecting to live Twitch chat (7TV enabled)…</div>';

    try {
      const ws = new WebSocket('wss://irc-ws.chat.twitch.tv:443');
      liveChatWs = ws;

      ws.onopen = () => {
        if (ws !== liveChatWs) return;
        const auth = getTwitchAuth();
        ws.send('CAP REQ :twitch.tv/tags twitch.tv/commands');
        if (auth) {
          ws.send(`PASS oauth:${auth.token}`);
          ws.send(`NICK ${auth.login}`);
        } else {
          const anonNick = `justinfan${Math.floor(10000 + Math.random() * 89999)}`;
          ws.send('PASS SCHMOOPIIE');
          ws.send(`NICK ${anonNick}`);
        }
        ws.send(`JOIN #${channelLogin}`);
        if (el.chatSidebarList && el.chatSidebarList.querySelector('.chat-sidebar-empty')) {
          el.chatSidebarList.innerHTML = '<div class="chat-sidebar-empty">Connected to live chat (7TV enabled)</div>';
        }
      };

      ws.onmessage = (evt) => {
        if (ws !== liveChatWs || !state.isWatchingLive) return;
        const lines = String(evt.data || '').split('\r\n');
        lines.forEach((line) => {
          if (!line) return;
          if (line.startsWith('PING ')) {
            try { ws.send(`PONG ${line.slice(5)}`); } catch (_) {}
            return;
          }
          if (line.includes('Login authentication failed') || line.includes('Improperly formatted auth')) {
            clearTwitchAuth();
                  return;
          }
          const privIdx = line.indexOf(' PRIVMSG #');
          if (privIdx === -1) return;
          const msgSep = line.indexOf(' :', privIdx);
          if (msgSep === -1) return;

          let tags = {};
          if (line.startsWith('@')) {
            const firstSpace = line.indexOf(' ');
            if (firstSpace > 1) {
              tags = parseIrcTags(line.slice(1, firstSpace));
            }
          }
          let body = line.slice(msgSep + 2);
          if (body.startsWith('\x01ACTION ') && body.endsWith('\x01')) {
            body = body.slice(8, -1);
          }

          const displayName = tags['display-name'] || 'Viewer';
          const color = tags.color || '';
          const bodyHtml = renderLiveMessageWithEmotes(body, tags.emotes || '');
          appendLiveChatLine(displayName, color, bodyHtml);
        });
      };

      ws.onclose = () => {
        if (ws !== liveChatWs) return;
        liveChatWs = null;
        if (state.isWatchingLive) {
          liveChatReconnectTimer = setTimeout(() => {
            if (state.isWatchingLive) connectLiveChatWs(channelLogin);
          }, 3000);
        }
      };
    } catch (_) {
      el.chatSidebarList.innerHTML = '<div class="chat-sidebar-empty">Unable to connect to live chat.</div>';
    }
  }

  let liveUptimeTimer = null;

  function formatCompactCount(n) {
    const num = Number(n) || 0;
    if (num >= 1000000) return `${(num / 1000000).toFixed(1).replace(/\.0$/, '')}M`;
    if (num >= 1000) return `${(num / 1000).toFixed(1).replace(/\.0$/, '')}K`;
    return num.toLocaleString();
  }

  function formatUptimeClock(startedIso) {
    const ms = Date.parse(startedIso || '');
    if (!Number.isFinite(ms)) return '';
    const totalSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    const d = Math.floor(totalSec / 86400);
    const h = Math.floor((totalSec % 86400) / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    const pad = (v) => String(v).padStart(2, '0');
    if (d > 0) return `${d}d ${pad(h)}:${pad(m)}:${pad(s)}`;
    return `${pad(h)}:${pad(m)}:${pad(s)}`;
  }

  function stopLiveUptimeTimer() {
    if (liveUptimeTimer) {
      clearInterval(liveUptimeTimer);
      liveUptimeTimer = null;
    }
  }

  function renderLiveStreamCard(liveData, channelLogin, isFallback) {
    const card = document.getElementById('live-stream-card');
    const vodInfo = document.getElementById('vod-player-info');
    if (!card) return;

    if (vodInfo) vodInfo.hidden = true;
    card.hidden = false;
    card.classList.toggle('is-fallback', isFallback);

    const displayName = liveData.channel || channelLogin;
    const liveTitle = liveData.title || `${displayName} on Twitch`;
    const twitchUrl = liveData.url || `https://www.twitch.tv/${encodeURIComponent(channelLogin)}`;
    const cleanGame = (liveData.game || '').trim();
    const boxArt = (liveData.game_box_art || '').trim();
    const avatar = (liveData.avatar || '').trim() || '/static/favicon.png';
    const isPartner = Boolean(liveData.is_partner);
    const followers = Number(liveData.followers) || 0;
    const viewers = Number(liveData.viewers) || 0;
    const startedAt = (liveData.started_at || '').trim();
    const tags = Array.isArray(liveData.tags) ? liveData.tags.filter(Boolean).slice(0, 6) : [];
    const primaryCh = (el.body && el.body.dataset && el.body.dataset.channel) || 'TenzinNiznet';

    const partnerSvg = isPartner
      ? '<svg class="live-partner-tick" viewBox="0 0 24 24" aria-label="Verified Partner"><path fill="currentColor" d="M12 2l2.39 1.73 2.94-.31 1.19 2.71 2.71 1.19-.31 2.94L22 12l-1.73 2.39.31 2.94-2.71 1.19-1.19 2.71-2.94-.31L12 22l-2.39-1.73-2.94.31-1.19-2.71-2.71-1.19.31-2.94L2 12l1.73-2.39-.31-2.94 2.71-1.19 1.19-2.71 2.94.31L12 2zm-1.2 13.4l5.15-5.15-1.41-1.41-3.74 3.74-1.74-1.74-1.41 1.41 3.15 3.15z"/></svg>'
      : '';

    const gameSlug = cleanGame
      ? `https://www.twitch.tv/directory/category/${encodeURIComponent(cleanGame.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, ''))}`
      : twitchUrl;

    const gameHtml = cleanGame
      ? `<a class="live-game-pill${boxArt ? '' : ' live-game-pill--noart'}" href="${escapeHtml(gameSlug)}" target="_blank" rel="noopener noreferrer">${
          boxArt ? `<img class="live-game-art" src="${escapeHtml(boxArt)}" alt="" loading="lazy">` : ''
        }<span>${escapeHtml(cleanGame)}</span></a>`
      : '';

    const tagsHtml = tags
      .map((t) => `<span class="live-tag-chip">${escapeHtml(t)}</span>`)
      .join('');

    const uptimeText = startedAt ? formatUptimeClock(startedAt) : '';
    const chatBtnLabel = state.chatMode === 'off' ? 'Show Chat' : 'Hide Chat';

    card.innerHTML = `
      <div class="live-card-left">
        <a class="live-avatar-wrap" href="${escapeHtml(twitchUrl)}" target="_blank" rel="noopener noreferrer" title="Open ${escapeHtml(displayName)} on Twitch">
          <img class="live-avatar-img" src="${escapeHtml(avatar)}" alt="${escapeHtml(displayName)}">
          <span class="live-avatar-badge">${isFallback ? '24/7' : 'LIVE'}</span>
        </a>
        <div class="live-identity">
          <div class="live-channel-row">
            <a class="live-channel-name" href="${escapeHtml(twitchUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(displayName)}${partnerSvg}</a>
            ${followers > 0 ? `<span class="live-followers-pill">${escapeHtml(formatCompactCount(followers))} followers</span>` : ''}
            ${isFallback ? `<span class="live-fallback-notice">${escapeHtml(primaryCh)} offline &middot; 24/7 Rerun</span>` : ''}
          </div>
          <h2 class="live-stream-title">${escapeHtml(liveTitle)}</h2>
          ${(gameHtml || tagsHtml) ? `<div class="live-meta-chips">${gameHtml}${tagsHtml}</div>` : ''}
        </div>
      </div>

      <div class="live-card-right">
        <div class="live-stats-row">
          <span class="live-stat-pill live-stat-pill--viewers" title="Current viewers">
            <span class="live-pulse-dot" aria-hidden="true"></span>
            <span>${escapeHtml(viewers.toLocaleString())} watching</span>
          </span>
          ${uptimeText ? `
          <span class="live-stat-pill" title="Stream uptime">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a10 10 0 1 0 10 10A10 10 0 0 0 12 2zm0 18a8 8 0 1 1 8-8 8 8 0 0 1-8 8zm.5-13H11v6l5.2 3.1.8-1.2-4.5-2.7z"/></svg>
            <span id="live-uptime-clock">${escapeHtml(uptimeText)}</span>
          </span>` : ''}
        </div>
        <div class="live-actions-row">
          <button type="button" id="live-card-chat-btn" class="btn-subtle">${chatBtnLabel}</button>
          <button type="button" id="live-card-popout-btn" class="btn-subtle" title="Open Twitch chat in a popup window">Popout Chat</button>
          <button type="button" id="live-card-copy-btn" class="btn-subtle" title="Copy link to live page">Copy Link</button>
          <a class="live-twitch-cta" href="${escapeHtml(twitchUrl)}" target="_blank" rel="noopener noreferrer">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M4.265 3 3 6.236v13.223h4.502V21l2.531.85 2.392-2.391h3.658l4.923-4.924V3H4.265zm15.052 10.691-2.813 2.814h-4.502l-2.391 2.391v-2.391H5.813V4.688h13.504v9.003zm-2.812-5.767v4.923h-1.688V7.924h1.688zm-4.502 0v4.923h-1.688V7.924h1.688z"/></svg>
            <span>Watch on Twitch</span>
          </a>
        </div>
      </div>
    `;

    const chatBtn = document.getElementById('live-card-chat-btn');
    if (chatBtn) {
      chatBtn.addEventListener('click', () => {
        state.chatMode = state.chatMode === 'off' ? 'side' : 'off';
        try { localStorage.setItem('vods_chat_mode', state.chatMode); } catch (_) {}
        updateChatToggleUi();
        chatBtn.textContent = state.chatMode === 'off' ? 'Show Chat' : 'Hide Chat';
      });
    }

    const popoutBtn = document.getElementById('live-card-popout-btn');
    if (popoutBtn) {
      popoutBtn.addEventListener('click', () => {
        const popUrl = `https://www.twitch.tv/popout/${encodeURIComponent(channelLogin)}/chat?popout=`;
        window.open(popUrl, `twitch_chat_${channelLogin}`, 'width=400,height=700,noopener,noreferrer');
      });
    }

    const copyBtn = document.getElementById('live-card-copy-btn');
    if (copyBtn) {
      copyBtn.addEventListener('click', async () => {
        const ok = await copyTextToClipboard(window.location.origin + '/');
        if (ok) {
          copyBtn.textContent = 'Copied!';
          setTimeout(() => { copyBtn.textContent = 'Copy Link'; }, 1400);
        }
      });
    }

    stopLiveUptimeTimer();
    if (startedAt) {
      liveUptimeTimer = setInterval(() => {
        const clockEl = document.getElementById('live-uptime-clock');
        if (!clockEl || !state.isWatchingLive) {
          stopLiveUptimeTimer();
          return;
        }
        clockEl.textContent = formatUptimeClock(startedAt);
      }, 1000);
    }
  }

  function selectLiveStream(liveData, opts) {
    const options = opts || {};
    if (!liveData || !liveData.live) return;

    const isFallback = Boolean(liveData.is_fallback);
    const channelLogin = (
      (liveData.channel || el.body.dataset.channel || 'tenzinniznet').trim().replace(/^@/, '').toLowerCase()
    );
    const alreadySameChannel = state.isWatchingLive && state.activeLiveChannel === channelLogin;
    const parentHost = window.location.hostname || 'tenzinvods.com';

    state.isWatchingLive = true;
    state.activeLiveChannel = channelLogin;
    state.activeVodId = null;
    el.deckSection.hidden = false;
    if (el.copyTimestampBtn) el.copyTimestampBtn.hidden = true;
    if (el.theaterStage) el.theaterStage.classList.add('is-live-stream');
    if (el.monitorViewport && !alreadySameChannel) {
      el.monitorViewport.classList.remove('is-controls-visible', 'is-cursor-hidden');
    }

    renderLiveStreamCard(liveData, channelLogin, isFallback);

    const liveTitle = liveData.title || `${liveData.channel || channelLogin} on Twitch`;
    el.deckTitle.textContent = liveTitle;
    el.monitorReelIndicator.hidden = true;
    el.tapeSelectorPanel.hidden = true;
    el.tapeSelectorGrid.innerHTML = '';

    // Finalize `#theater-stage` grid columns (`is-live-stream` + chat sidebar)
    // and snap into view BEFORE mounting the Twitch iframe so Chrome's IOv2
    // (`trackVisibility: true, delay: 1000`, `viewport_threshold: 0.5`) sees
    // an unclipped, unoccluded, 100%-in-viewport iframe from frame 0.
    updateChatToggleUi();
    if (options.scrollToDeck) {
      try {
        el.deckSection.scrollIntoView({ behavior: 'auto', block: 'start' });
      } catch (_) {}
    }

    if (!alreadySameChannel) {
      chatRenderNonce += 1;
      const liveNonce = chatRenderNonce;
      destroyChatPlayer();
      state.chatComments = null;

      if (el.chatSidebar) {
        el.chatSidebar.classList.add('is-live-chat');
      }
      if (el.chatSidebarList) {
        const chatSrc = `https://www.twitch.tv/embed/${encodeURIComponent(channelLogin)}/chat?parent=${encodeURIComponent(parentHost)}&darkpopout`;
        el.chatSidebarList.classList.add('is-live-embed');
        el.chatSidebarList.innerHTML = `
          <iframe
            class="live-chat-iframe"
            src="${chatSrc}"
            title="${escapeHtml(channelLogin)} live Twitch chat"
          ></iframe>
        `;
      }

      const mountLiveTwitchPlayer = () => {
        if (liveNonce !== chatRenderNonce || !state.isWatchingLive) return;

        const svVol = getSavedVolume();
        const targetVol = svVol.volume > 0 ? svVol.volume : svVol.lastVolume > 0 ? svVol.lastVolume : 0.8;

        if (window.Twitch && typeof window.Twitch.Player === 'function') {
          const mountId = `twitch-live-${liveNonce}`;
          el.monitorViewport.innerHTML = `<div id="${mountId}" class="monitor-iframe"></div>`;
          try {
            // Mount with `allow="autoplay"`, `muted: false`, and `volume: targetVol`
            // directly in the iframe query string. With `.theater-stage.is-live-stream`
            // unclipping `.player-frame` and elevating it (`z-index: 2`) above
            // `#chat-sidebar`'s `box-shadow`, Chrome IOv2 reports `isVisible: true`:
            // - When sound is allowed (Firefox, high-MEI Chrome, or sticky activation
            //   on `tenzinvods.com`), Twitch autoplays immediately WITH SOUND.
            // - When Chrome blocks cold unmuted audio, Twitch's own `player-core`
            //   (`onSinkStop`) natively falls back to muted playback (`paused: false`)
            //   without freezing.
            // Never call `tp.setMuted(true)` on timers (which forcibly remutes
            // buffering/unmuted streams) and never call `tp.setMuted(false)` from
            // outer-window `pointerdown` (which lacks cross-origin iframe user
            // activation in Chrome and causes Chrome to pause `<video>`).
            let tp;
            const ALLOW_TWITCH_IFRAME = 'autoplay; fullscreen; encrypted-media; picture-in-picture';
            const injectAllow = (node) => {
              try {
                if (node && node.tagName === 'IFRAME') {
                  node.setAttribute('allow', ALLOW_TWITCH_IFRAME);
                }
              } catch (_) {}
            };
            const origAppendChild = Node.prototype.appendChild;
            const origAppend = Element.prototype.append;
            const origInsertBefore = Node.prototype.insertBefore;
            Node.prototype.appendChild = function (child) {
              injectAllow(child);
              return origAppendChild.call(this, child);
            };
            Element.prototype.append = function (...nodes) {
              nodes.forEach(injectAllow);
              return origAppend.apply(this, nodes);
            };
            Node.prototype.insertBefore = function (child, ref) {
              injectAllow(child);
              return origInsertBefore.call(this, child, ref);
            };
            try {
              tp = new window.Twitch.Player(mountId, {
                channel: channelLogin,
                parent: [parentHost],
                width: '100%',
                height: '100%',
                autoplay: true,
                muted: false,
                volume: targetVol,
              });
              liveTwitchPlayer = tp;
            } finally {
              Node.prototype.appendChild = origAppendChild;
              Element.prototype.append = origAppend;
              Node.prototype.insertBefore = origInsertBefore;
            }
            const mountEl = document.getElementById(mountId);
            const innerIframe = mountEl ? mountEl.querySelector('iframe') : null;
            if (innerIframe) {
              innerIframe.classList.add('monitor-iframe');
              innerIframe.setAttribute('allow', ALLOW_TWITCH_IFRAME);
            }

            let startedPlaying = false;
            let observedUnmuted = false;
            const markPlaying = () => {
              startedPlaying = true;
            };

            ['PLAYING', 'PLAY', 'VIDEO_PLAY'].forEach((ev) => {
              if (window.Twitch.Player[ev]) {
                tp.addEventListener(window.Twitch.Player[ev], markPlaying);
              }
            });

            let readyHandled = false;
            const onReady = () => {
              if (readyHandled || liveNonce !== chatRenderNonce || !state.isWatchingLive) return;
              readyHandled = true;
              try {
                if (typeof tp.setVolume === 'function') tp.setVolume(targetVol);
              } catch (_) {}

              // Single play-only safety retry after Twitch's IOv2 ~1000ms
              // observation delay if the player is still sitting in `Idle` or
              // `Ready` (never while `Buffering` or `Playing`, and never muting).
              setTimeout(() => {
                if (liveNonce !== chatRenderNonce || !state.isWatchingLive || startedPlaying) return;
                try {
                  const st =
                    typeof tp.getPlayerState === 'function' ? tp.getPlayerState() : null;
                  const pb = st && st.playback ? String(st.playback) : '';
                  if (!st || pb === 'Idle' || pb === 'Ready') {
                    if (typeof tp.play === 'function') tp.play();
                  }
                } catch (_) {}
              }, 2200);

              if (liveVolumePollTimer) clearInterval(liveVolumePollTimer);
              liveVolumePollTimer = setInterval(() => {
                if (liveNonce !== chatRenderNonce || !state.isWatchingLive) return;
                try {
                  if (typeof tp.getPlayerState !== 'function') return;
                  const st = tp.getPlayerState();
                  if (!st || st.playback !== 'Playing') return;
                  if (typeof tp.getVolume !== 'function' || typeof tp.getMuted !== 'function') return;
                  const v = Number(tp.getVolume());
                  if (!Number.isFinite(v)) return;
                  const isMuted = Boolean(tp.getMuted());
                  if (!isMuted) {
                    observedUnmuted = true;
                    setLiveUnmutedFlag(true);
                    if (v > 0) saveVolumeSetting(v, false);
                  } else if (observedUnmuted) {
                    // Only persist `muted: true` if the viewer intentionally
                    // muted an unmuted live stream (never overwrite saved VOD
                    // volume with browser cold-load AUDIO_BLOCKED auto-mute).
                    setLiveUnmutedFlag(false);
                    saveVolumeSetting(v, true);
                  }
                } catch (_) {}
              }, 2000);
            };

            ['READY', 'VIDEO_READY'].forEach((ev) => {
              if (window.Twitch.Player[ev]) {
                tp.addEventListener(window.Twitch.Player[ev], onReady);
              }
            });
          } catch (_) {}
        } else {
          const playerSrc = `https://player.twitch.tv/?channel=${encodeURIComponent(channelLogin)}&parent=${encodeURIComponent(parentHost)}&autoplay=true&muted=false&volume=${encodeURIComponent(targetVol.toFixed(2))}`;
          el.monitorViewport.innerHTML = `
            <iframe
              class="monitor-iframe"
              src="${playerSrc}"
              title="${escapeHtml(liveTitle)}"
              allow="autoplay; fullscreen; encrypted-media; picture-in-picture"
              allowfullscreen
            ></iframe>
          `;
        }
      };

      mountLiveTwitchPlayer();
      renderCatalogViews();
    }
  }

  function restoreDateSubheaderDom() {
    stopLiveUptimeTimer();
    const liveCard = document.getElementById('live-stream-card');
    const vodInfo = document.getElementById('vod-player-info');
    if (!state.isWatchingLive) {
      if (liveCard) liveCard.hidden = true;
      if (vodInfo) vodInfo.hidden = false;
      if (el.theaterStage) {
        el.theaterStage.classList.remove('is-live-stream');
      }
    }
    const subheaderEl = document.getElementById('deck-streamed-subheader');
    if (subheaderEl && !subheaderEl.textContent.trim().startsWith('Streamed')) {
      subheaderEl.innerHTML = '<span>Streamed</span><span id="deck-date">--</span>';
      el.deckDate = document.getElementById('deck-date');
    }
    const submetaDot = document.querySelector('.player-submeta .meta-dot');
    if (submetaDot) submetaDot.hidden = false;
    if (el.deckDuration) el.deckDuration.hidden = false;
  }

  async function pollTwitchLive() {
    const twitchBtn = document.getElementById('header-twitch-link');

    try {
      const resp = await fetch('/api/live', {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      state.liveData = data && data.live ? data : null;

      // Sync streamer avatar & partner badge onto the VOD broadcast card
      if (data && data.avatar) {
        const vodAv = document.getElementById('vod-card-avatar');
        if (vodAv) vodAv.src = data.avatar;
      }
      if (data && data.is_partner) {
        const vodTick = document.getElementById('vod-partner-tick');
        if (vodTick) vodTick.hidden = false;
      }

      if (!data || !data.live) {
        if (twitchBtn) {
          twitchBtn.classList.remove('is-live');
          twitchBtn.title = 'Twitch';
        }
        const fb = data && data.fallback_live && data.fallback_live.live ? data.fallback_live : null;
        if (fb) {
          const route = parseInitialRoute();
          if (state.isWatchingLive || (!route.vodId && !state.userSelectedVod)) {
            selectLiveStream(fb);
          }
        }
        return;
      }

      if (twitchBtn) {
        twitchBtn.classList.add('is-live');
        if (data.url) twitchBtn.href = data.url;
        const tip = ['LIVE on Twitch'];
        if (data.game) tip.push(data.game);
        if (typeof data.viewers === 'number' && data.viewers > 0) {
          tip.push(`${data.viewers.toLocaleString()} watching`);
        }
        if (data.title) tip.push(`— ${data.title}`);
        twitchBtn.title = tip.join(' · ');
      }

      // Auto-load the live stream as the main video on home page (unless viewing a deep-linked or user-clicked VOD)
      const route = parseInitialRoute();
      if (state.isWatchingLive || (!route.vodId && !state.userSelectedVod)) {
        selectLiveStream(data);
      }
    } catch (_) {}
  }

  // Clicking the live Twitch top-bar button switches the main player to the embedded live stream
  const headerTwitchEl = document.getElementById('header-twitch-link');
  if (headerTwitchEl) {
    headerTwitchEl.addEventListener('click', (e) => {
      if (state.liveData && state.liveData.live) {
        e.preventDefault();
        state.userSelectedVod = false;
        selectLiveStream(state.liveData, { scrollToDeck: true });
      }
    });
  }

  // Restore "Streamed DD/MM/YYYY" subheader when switching from live stream back to a VOD
  const origRenderDeck = renderDeck;
  renderDeck = function (vod, partIndex, opts) {
    restoreDateSubheaderDom();
    return origRenderDeck(vod, partIndex, opts);
  };

  const twitchLoginBtn = document.getElementById('twitch-login-btn');
  if (twitchLoginBtn) {
    twitchLoginBtn.addEventListener('click', () => {
      const clientId = ((el.body && el.body.dataset && el.body.dataset.twitchClientId) || '').trim();
      if (!clientId) return;
      const bytes = new Uint8Array(16);
      window.crypto.getRandomValues(bytes);
      const stateVal = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
      try {
        sessionStorage.setItem('twitch_oauth_state', stateVal);
        sessionStorage.setItem('twitch_oauth_return', '/');
      } catch (_) {}
      const redirectUri = `${window.location.origin}/auth/twitch/callback`;
      const url =
        `https://id.twitch.tv/oauth2/authorize?client_id=${encodeURIComponent(clientId)}` +
        `&redirect_uri=${encodeURIComponent(redirectUri)}` +
        `&response_type=token&state=${encodeURIComponent(stateVal)}`;
      window.location.href = url;
    });
  }

  const twitchLogoutBtn = document.getElementById('twitch-logout-btn');
  if (twitchLogoutBtn) {
    twitchLogoutBtn.addEventListener('click', () => {
      clearTwitchAuth();
      updateHeaderAuthUi();
    });
  }

  const chatSendForm = document.getElementById('chat-send-form');
  const chatSendInput = document.getElementById('chat-send-input');
  if (chatSendForm && chatSendInput) {
    chatSendForm.addEventListener('submit', (e) => {
      e.preventDefault();
      const text = chatSendInput.value.trim();
      const auth = getTwitchAuth();
      if (!text || !auth || !state.isWatchingLive || !state.activeLiveChannel) return;
      if (!liveChatWs || liveChatWs.readyState !== WebSocket.OPEN) return;
      try {
        liveChatWs.send(`PRIVMSG #${state.activeLiveChannel} :${text}`);
        appendLiveChatLine(auth.login, '#a970ff', renderTextWithThirdPartyEmotes(text));
        chatSendInput.value = '';
      } catch (_) {}
    });
  }

  const delCancelBtn = document.getElementById('delete-vod-cancel-btn');
  const delConfirmBtn = document.getElementById('delete-vod-confirm-btn');
  const delModalBackdrop = document.getElementById('delete-vod-modal');
  if (delCancelBtn) delCancelBtn.addEventListener('click', closeDeleteVodModal);
  if (delConfirmBtn) delConfirmBtn.addEventListener('click', executeDeleteVod);
  if (delModalBackdrop) {
    delModalBackdrop.addEventListener('click', (e) => {
      if (e.target === delModalBackdrop) closeDeleteVodModal();
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && delModalBackdrop && !delModalBackdrop.hidden) {
      closeDeleteVodModal();
    }
  });

  /* ------------------------------------------------------------------------
     Left-Side Streamer Twitch Chat Logs Drawer
     ------------------------------------------------------------------------ */
  const logsTabBtn = document.getElementById('streamer-logs-tab');
  const logsDrawer = document.getElementById('streamer-logs-drawer');
  const logsCloseBtn = document.getElementById('streamer-logs-close');
  const logsCopyAllBtn = document.getElementById('streamer-logs-copy-all');
  const logsRefreshBtn = document.getElementById('streamer-logs-refresh');
  const logsFilterSel = document.getElementById('streamer-logs-channel-filter');
  const logsListEl = document.getElementById('streamer-logs-list');
  const logsSubtitleEl = document.getElementById('streamer-logs-subtitle');
  const logsUpdatedEl = document.getElementById('streamer-logs-updated');

  let streamerLogsData = null;
  let streamerLogsLoading = false;
  let streamerLogsFetchedAtMs = 0;
  let streamerLogsAutoTimer = null;
  let pendingLogHighlightId = '';
  let pendingLogChannel = '';

  function buildStreamerLogShareUrl(channel, msgId) {
    const u = new URL(window.location.href);
    u.hash = '';
    u.searchParams.set('logs', channel ? String(channel).toLowerCase() : '1');
    if (msgId) {
      u.searchParams.set('log', String(msgId));
    } else {
      u.searchParams.delete('log');
    }
    return u.toString();
  }

  async function copyTextToClipboard(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {}
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  function formatRelativeTime(isoStr) {
    const ms = Date.parse(isoStr || '');
    if (!Number.isFinite(ms)) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (diffSec < 60) return `${diffSec}s ago`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
    const days = Math.floor(diffSec / 86400);
    if (days < 30) return `${days}d ago`;
    const d = new Date(ms);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  }

  function renderLogTextWithEmotesAndLinks(text, ircEmotes) {
    const raw = String(text || '');
    const chars = Array.from(raw);
    const spans = Array.isArray(ircEmotes) ? ircEmotes : [];

    function renderPlainSegment(seg) {
      if (!seg) return '';
      const urlRe = /(https?:\/\/[^\s<>()"']{1,400})/g;
      let out = '';
      let last = 0;
      let m;
      while ((m = urlRe.exec(seg)) !== null) {
        if (m.index > last) {
          out += renderTextWithThirdPartyEmotes(seg.slice(last, m.index));
        }
        const url = m[1];
        out += `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(url)}</a>`;
        last = m.index + url.length;
      }
      if (last < seg.length) {
        out += renderTextWithThirdPartyEmotes(seg.slice(last));
      }
      return out;
    }

    if (!spans.length) {
      return renderPlainSegment(raw);
    }

    const parts = [];
    let cursor = 0;
    for (let i = 0; i < spans.length; i += 1) {
      const sp = spans[i];
      const s = Number(sp.start);
      const e = Number(sp.end);
      if (!Number.isFinite(s) || !Number.isFinite(e) || s < cursor || e >= chars.length) continue;
      if (s > cursor) {
        parts.push(renderPlainSegment(chars.slice(cursor, s).join('')));
      }
      const alt = escapeHtml(chars.slice(s, e + 1).join(''));
      const eid = encodeURIComponent(String(sp.id || ''));
      parts.push(
        `<img class="chat-emote" src="https://static-cdn.jtvnw.net/emoticons/v2/${eid}/default/dark/1.0" alt="${alt}" title="${alt}" loading="lazy">`
      );
      cursor = e + 1;
    }
    if (cursor < chars.length) {
      parts.push(renderPlainSegment(chars.slice(cursor).join('')));
    }
    return parts.join('');
  }

  function renderStreamerLogs() {
    if (!logsListEl) return;
    if (!streamerLogsData || !Array.isArray(streamerLogsData.messages)) {
      logsListEl.innerHTML = '<div class="streamer-logs-empty">No recent messages found.</div>';
      return;
    }

    const selectedChan = logsFilterSel ? String(logsFilterSel.value || '').toLowerCase() : '';
    const msgs = selectedChan
      ? streamerLogsData.messages.filter((m) => String(m.channel || '').toLowerCase() === selectedChan)
      : streamerLogsData.messages;

    if (!msgs.length) {
      logsListEl.innerHTML = '<div class="streamer-logs-empty">No messages in this channel.</div>';
      return;
    }

    const linkIconSvg =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3.9 12c0-1.71 1.39-3.1 3.1-3.1h4V7H7a5 5 0 0 0 0 10h4v-1.9H7c-1.71 0-3.1-1.39-3.1-3.1zM8 13h8v-2H8v2zm9-6h-4v1.9h4c1.71 0 3.1 1.39 3.1 3.1s-1.39 3.1-3.1 3.1h-4V17h4a5 5 0 0 0 0-10z"/></svg>';

    logsListEl.innerHTML = msgs
      .map((m) => {
        const ch = String(m.channel || '').toLowerCase();
        const mid = String(m.id || '');
        const rel = formatRelativeTime(m.timestamp);
        const exact = m.timestamp ? new Date(m.timestamp).toLocaleString() : '';
        const bodyHtml = renderLogTextWithEmotesAndLinks(m.text, m.emotes);
        const isHi = pendingLogHighlightId && mid === pendingLogHighlightId;
        return `
          <div class="streamer-log-row${isHi ? ' is-highlighted' : ''}" data-log-id="${escapeHtml(mid)}" data-log-channel="${escapeHtml(ch)}">
            <div class="streamer-log-meta">
              <a class="streamer-log-chan" href="https://www.twitch.tv/${encodeURIComponent(ch)}" target="_blank" rel="noopener noreferrer">#${escapeHtml(ch)}</a>
              <div class="streamer-log-meta-right">
                <span class="streamer-log-time" title="${escapeHtml(exact)}">${escapeHtml(rel)}</span>
                <button type="button" class="streamer-log-copy-btn" data-copy-log-id="${escapeHtml(mid)}" data-copy-log-channel="${escapeHtml(ch)}" title="Copy link to this message" aria-label="Copy link to this message">${linkIconSvg}</button>
              </div>
            </div>
            <div class="streamer-log-text">${bodyHtml}</div>
          </div>
        `;
      })
      .join('');

    if (pendingLogHighlightId) {
      const targetRow = Array.from(logsListEl.querySelectorAll('.streamer-log-row')).find(
        (row) => row.getAttribute('data-log-id') === pendingLogHighlightId
      );
      if (targetRow) {
        requestAnimationFrame(() => {
          targetRow.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      }
    }
  }

  function populateLogsChannelFilter() {
    if (!logsFilterSel || !streamerLogsData) return;
    const prev = pendingLogChannel || logsFilterSel.value;
    const chans = Array.isArray(streamerLogsData.channels) ? streamerLogsData.channels : [];
    const total = Array.isArray(streamerLogsData.messages) ? streamerLogsData.messages.length : 0;
    logsFilterSel.innerHTML =
      `<option value="">All channels (${total})</option>` +
      chans
        .map((c) => `<option value="${escapeHtml(c.channel)}">#${escapeHtml(c.channel)} (${c.count})</option>`)
        .join('');
    if (prev && chans.some((c) => c.channel === prev)) {
      logsFilterSel.value = prev;
    }
    pendingLogChannel = '';
    if (logsSubtitleEl) {
      logsSubtitleEl.textContent = `${total} messages across ${chans.length} channels`;
    }
    if (logsUpdatedEl && streamerLogsData.fetched_at) {
      logsUpdatedEl.textContent = `Updated ${formatRelativeTime(streamerLogsData.fetched_at)}`;
    }
  }

  async function loadStreamerLogs(forceRefresh) {
    if (streamerLogsLoading || !logsListEl) return;
    const doForce = Boolean(forceRefresh && state.isAdmin);
    streamerLogsLoading = true;
    if (logsRefreshBtn && doForce) logsRefreshBtn.classList.add('is-spinning');
    if (!streamerLogsData) {
      logsListEl.innerHTML = '<div class="streamer-logs-empty">Loading recent messages...</div>';
    }
    try {
      const url = doForce ? '/api/streamer-logs?refresh=1' : '/api/streamer-logs';
      const headers = { Accept: 'application/json' };
      if (doForce) {
        const auth = getTwitchAuth();
        if (auth && auth.token) {
          headers.Authorization = `Bearer ${auth.token}`;
        }
      }
      const resp = await fetch(url, {
        headers,
        cache: 'no-store',
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      streamerLogsData = await resp.json();
      streamerLogsFetchedAtMs = Date.now();
      populateLogsChannelFilter();
      renderStreamerLogs();
    } catch (_) {
      if (!streamerLogsData) {
        logsListEl.innerHTML = '<div class="streamer-logs-empty">Could not load chat logs right now.</div>';
      }
    } finally {
      streamerLogsLoading = false;
      if (logsRefreshBtn) logsRefreshBtn.classList.remove('is-spinning');
    }
  }

  let sideDrawerBoundsRaf = 0;

  function syncSideDrawerBounds() {
    const header = document.querySelector('.site-header');
    const footer = document.querySelector('.archive-footer');
    const topPx = header ? Math.max(0, Math.round(header.getBoundingClientRect().bottom)) : 61;
    const bottomPx = footer ? Math.max(0, Math.ceil(window.innerHeight - footer.getBoundingClientRect().top)) : 0;
    document.documentElement.style.setProperty('--drawer-top', `${topPx}px`);
    document.documentElement.style.setProperty('--drawer-bottom', `${bottomPx}px`);
  }

  function scheduleSideDrawerBoundsSync() {
    if (sideDrawerBoundsRaf) return;
    sideDrawerBoundsRaf = requestAnimationFrame(() => {
      sideDrawerBoundsRaf = 0;
      syncSideDrawerBounds();
    });
  }

  window.addEventListener('scroll', scheduleSideDrawerBoundsSync, { passive: true });
  window.addEventListener('resize', scheduleSideDrawerBoundsSync, { passive: true });
  if (typeof ResizeObserver === 'function' && document.body) {
    try {
      new ResizeObserver(scheduleSideDrawerBoundsSync).observe(document.body);
    } catch (_) {}
  }
  syncSideDrawerBounds();

  function setLogsDrawerOpen(open) {
    if (!logsDrawer || !logsTabBtn) return;
    if (open) {
      syncSideDrawerBounds();
      logsDrawer.hidden = false;
      requestAnimationFrame(() => logsDrawer.classList.add('is-open'));
      logsTabBtn.setAttribute('aria-expanded', 'true');
      if (logsRefreshBtn) logsRefreshBtn.hidden = !state.isAdmin;
      if (!streamerLogsData || (Date.now() - streamerLogsFetchedAtMs) >= 30000) {
        loadStreamerLogs(false);
      } else {
        renderStreamerLogs();
      }
      if (!streamerLogsAutoTimer) {
        streamerLogsAutoTimer = setInterval(() => {
          if (logsDrawer && logsDrawer.classList.contains('is-open') && !document.hidden) {
            loadStreamerLogs(false);
          }
        }, 60000);
      }
    } else {
      logsDrawer.classList.remove('is-open');
      logsTabBtn.setAttribute('aria-expanded', 'false');
      if (streamerLogsAutoTimer) {
        clearInterval(streamerLogsAutoTimer);
        streamerLogsAutoTimer = null;
      }
      setTimeout(() => {
        if (!logsDrawer.classList.contains('is-open')) logsDrawer.hidden = true;
      }, 220);
    }
  }

  if (logsTabBtn && logsDrawer) {
    logsTabBtn.addEventListener('click', () => {
      const isOpen = logsDrawer.classList.contains('is-open');
      setLogsDrawerOpen(!isOpen);
    });
    if (logsCloseBtn) {
      logsCloseBtn.addEventListener('click', () => setLogsDrawerOpen(false));
    }
    if (logsCopyAllBtn) {
      logsCopyAllBtn.addEventListener('click', async () => {
        const ch = logsFilterSel ? String(logsFilterSel.value || '').trim().toLowerCase() : '';
        const shareUrl = buildStreamerLogShareUrl(ch, '');
        const ok = await copyTextToClipboard(shareUrl);
        if (ok) {
          logsCopyAllBtn.classList.add('is-copied');
          const origTitle = logsCopyAllBtn.title;
          logsCopyAllBtn.title = 'Link copied!';
          setTimeout(() => {
            logsCopyAllBtn.classList.remove('is-copied');
            logsCopyAllBtn.title = origTitle;
          }, 1500);
        }
      });
    }
    if (logsListEl) {
      logsListEl.addEventListener('click', async (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest('.streamer-log-copy-btn') : null;
        if (!btn) return;
        const mid = btn.getAttribute('data-copy-log-id') || '';
        const ch = btn.getAttribute('data-copy-log-channel') || '';
        const shareUrl = buildStreamerLogShareUrl(ch, mid);
        const ok = await copyTextToClipboard(shareUrl);
        if (ok) {
          const origHtml = btn.innerHTML;
          btn.classList.add('is-copied');
          btn.textContent = 'Copied';
          setTimeout(() => {
            btn.classList.remove('is-copied');
            btn.innerHTML = origHtml;
          }, 1400);
        }
      });
    }
    if (logsRefreshBtn) {
      logsRefreshBtn.addEventListener('click', () => loadStreamerLogs(true));
    }
    if (logsFilterSel) {
      logsFilterSel.addEventListener('change', () => {
        pendingLogHighlightId = '';
        renderStreamerLogs();
      });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && logsDrawer.classList.contains('is-open')) {
        setLogsDrawerOpen(false);
      }
    });

    // Auto-open & highlight if visited via a shared chat log link (?logs=...&log=...)
    try {
      const sp = new URLSearchParams(window.location.search);
      const logsParam = (sp.get('logs') || '').trim().toLowerCase();
      const logIdParam = (sp.get('log') || '').trim();
      if (logsParam || logIdParam) {
        if (logsParam && logsParam !== '1' && logsParam !== 'true') {
          pendingLogChannel = logsParam;
        }
        if (logIdParam) {
          pendingLogHighlightId = logIdParam;
        }
        setLogsDrawerOpen(true);
      }
    } catch (_) {}
  }

  /* ------------------------------------------------------------------------
     Left-Side Saved Twitch Clips Panel & Inline Clip Player
     ------------------------------------------------------------------------ */
  const clipsTabBtn = document.getElementById('clips-tab');
  const clipsDrawer = document.getElementById('clips-drawer');
  const clipsCloseBtn = document.getElementById('clips-close');
  const clipsCopyAllBtn = document.getElementById('clips-copy-all');
  const clipsRefreshBtn = document.getElementById('clips-refresh');
  const clipsSearchInput = document.getElementById('clips-search');
  const clipsSortSel = document.getElementById('clips-sort');
  const clipsListEl = document.getElementById('clips-list');
  const clipsSubtitleEl = document.getElementById('clips-subtitle');
  const clipsPlayerWrap = document.getElementById('clips-player-wrap');
  const clipsPlayerTitle = document.getElementById('clips-player-title');
  const clipsPlayerSlot = document.getElementById('clips-player-slot');
  const clipsPlayerClose = document.getElementById('clips-player-close');

  let clipsData = null;
  let clipsLoading = false;
  let clipsSearchTimer = null;
  let pendingClipSlug = '';

  function buildClipShareUrl(slug) {
    const u = new URL(window.location.href);
    u.hash = '';
    u.searchParams.delete('logs');
    u.searchParams.delete('log');
    u.searchParams.set('clips', '1');
    if (slug) {
      u.searchParams.set('clip', String(slug));
    } else {
      u.searchParams.delete('clip');
    }
    return u.toString();
  }

  function formatClipDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${m}:${String(rem).padStart(2, '0')}`;
  }

  function closeInlineClipPlayer() {
    if (clipsPlayerSlot) clipsPlayerSlot.innerHTML = '';
    if (clipsPlayerWrap) clipsPlayerWrap.hidden = true;
  }

  function openInlineClipPlayer(clip) {
    if (!clip || !clipsPlayerWrap || !clipsPlayerSlot) return;
    const parentHost = window.location.hostname || 'tenzinvods.com';
    const slug = encodeURIComponent(String(clip.slug || ''));
    const src = `https://clips.twitch.tv/embed?clip=${slug}&parent=${encodeURIComponent(parentHost)}&autoplay=true`;
    if (clipsPlayerTitle) clipsPlayerTitle.textContent = clip.title || clip.slug;
    clipsPlayerWrap.hidden = false;
    clipsPlayerSlot.innerHTML = `<iframe src="${src}" allowfullscreen title="${escapeHtml(clip.title || 'Twitch Clip')}"></iframe>`;
  }

  function renderClipsList() {
    if (!clipsListEl) return;
    const list = clipsData && Array.isArray(clipsData.clips) ? clipsData.clips : [];
    const total = clipsData ? Number(clipsData.total_count) || list.length : 0;
    if (clipsSubtitleEl) {
      clipsSubtitleEl.textContent = `${total.toLocaleString()} saved clip${total === 1 ? '' : 's'}`;
    }
    if (!list.length) {
      clipsListEl.innerHTML = '<div class="streamer-logs-empty">No clips found yet.</div>';
      return;
    }

    const archivedVodIds = new Set(
      (Array.isArray(state.vods) ? state.vods : []).map((v) => String(v.vod_id || ''))
    );

    const playSvg =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>';

    clipsListEl.innerHTML = list
      .map((c) => {
        const slug = String(c.slug || '');
        const rel = formatRelativeTime(c.created_at);
        const exact = c.created_at ? new Date(c.created_at).toLocaleString() : '';
        const curator = c.curator_name || c.curator_login || 'viewer';
        const views = Number(c.view_count) || 0;
        const dur = formatClipDuration(c.duration_sec);
        const isHi = pendingClipSlug && slug === pendingClipSlug;
        const hasVod = c.vod_id && archivedVodIds.has(String(c.vod_id));
        const vodHref = hasVod
          ? `/vod/${encodeURIComponent(c.vod_id)}${c.vod_offset_sec != null ? `?t=${Math.max(0, Number(c.vod_offset_sec) || 0)}` : ''}`
          : '';
        return `
          <article class="clip-log-card${isHi ? ' is-highlighted' : ''}" data-clip-slug="${escapeHtml(slug)}">
            <div class="clip-card-top">
              <button type="button" class="clip-thumb-btn" data-play-clip="${escapeHtml(slug)}" title="Play clip">
                ${c.thumbnail_url ? `<img class="clip-thumb-img" src="${escapeHtml(c.thumbnail_url)}" alt="" loading="lazy">` : ''}
                <span class="clip-thumb-play">${playSvg}</span>
                ${c.duration_sec > 0 ? `<span class="clip-thumb-dur">${escapeHtml(dur)}</span>` : ''}
              </button>
              <div class="clip-card-info">
                <h3 class="clip-card-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</h3>
                <div class="clip-card-meta">
                  <span>by <span class="clip-card-curator">${escapeHtml(curator)}</span></span>
                  <span>${escapeHtml(views.toLocaleString())} views</span>
                  <span title="${escapeHtml(exact)}">${escapeHtml(rel)}</span>
                </div>
                ${c.game ? `<div class="clip-card-meta"><span>${escapeHtml(c.game)}</span></div>` : ''}
              </div>
            </div>
            <div class="clip-card-actions">
              <button type="button" class="clip-action-pill" data-play-clip="${escapeHtml(slug)}">Play</button>
              <a class="clip-action-pill" href="/api/clips/${encodeURIComponent(slug)}/download" download title="Download clip MP4">Download</a>
              <button type="button" class="clip-action-pill" data-copy-clip="${escapeHtml(slug)}">Copy Link</button>
              <a class="clip-action-pill" href="${escapeHtml(c.url)}" target="_blank" rel="noopener noreferrer">Twitch &nearr;</a>
              ${hasVod ? `<a class="clip-action-pill clip-action-pill--vod" href="${escapeHtml(vodHref)}">Jump to VOD</a>` : ''}
            </div>
          </article>
        `;
      })
      .join('');

    if (pendingClipSlug) {
      const target = Array.from(clipsListEl.querySelectorAll('.clip-log-card')).find(
        (elCard) => elCard.getAttribute('data-clip-slug') === pendingClipSlug
      );
      const matchObj = list.find((c) => String(c.slug) === pendingClipSlug);
      if (target) {
        requestAnimationFrame(() => {
          target.scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
      }
      if (matchObj && clipsPlayerWrap && clipsPlayerWrap.hidden) {
        openInlineClipPlayer(matchObj);
      }
    }
  }

  async function loadChannelClips(forceRefresh) {
    if (clipsLoading || !clipsListEl) return;
    clipsLoading = true;
    if (clipsRefreshBtn) clipsRefreshBtn.classList.add('is-spinning');
    if (!clipsData) {
      clipsListEl.innerHTML = '<div class="streamer-logs-empty">Loading saved clips...</div>';
    }
    try {
      const sort = clipsSortSel ? clipsSortSel.value : 'newest';
      const q = clipsSearchInput ? clipsSearchInput.value.trim() : '';
      const params = new URLSearchParams({ sort, limit: '150' });
      if (q) params.set('q', q);
      if (forceRefresh) params.set('refresh', '1');
      const resp = await fetch(`/api/clips?${params.toString()}`, {
        headers: { Accept: 'application/json' },
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      clipsData = await resp.json();
      renderClipsList();
    } catch (_) {
      if (!clipsData) {
        clipsListEl.innerHTML = '<div class="streamer-logs-empty">Could not load clips right now.</div>';
      }
    } finally {
      clipsLoading = false;
      if (clipsRefreshBtn) clipsRefreshBtn.classList.remove('is-spinning');
    }
  }

  function setClipsDrawerOpen(open) {
    if (!clipsDrawer || !clipsTabBtn) return;
    if (open) {
      if (logsDrawer && logsDrawer.classList.contains('is-open')) {
        setLogsDrawerOpen(false);
      }
      syncSideDrawerBounds();
      clipsDrawer.hidden = false;
      requestAnimationFrame(() => clipsDrawer.classList.add('is-open'));
      clipsTabBtn.setAttribute('aria-expanded', 'true');
      loadChannelClips(false);
    } else {
      closeInlineClipPlayer();
      clipsDrawer.classList.remove('is-open');
      clipsTabBtn.setAttribute('aria-expanded', 'false');
      setTimeout(() => {
        if (!clipsDrawer.classList.contains('is-open')) clipsDrawer.hidden = true;
      }, 220);
    }
  }

  // Ensure opening Chat Logs closes Clips drawer cleanly
  if (logsTabBtn) {
    logsTabBtn.addEventListener('click', () => {
      if (clipsDrawer && clipsDrawer.classList.contains('is-open')) {
        setClipsDrawerOpen(false);
      }
    }, true);
  }

  if (clipsTabBtn && clipsDrawer) {
    clipsTabBtn.addEventListener('click', () => {
      const isOpen = clipsDrawer.classList.contains('is-open');
      setClipsDrawerOpen(!isOpen);
    });
    if (clipsCloseBtn) {
      clipsCloseBtn.addEventListener('click', () => setClipsDrawerOpen(false));
    }
    if (clipsPlayerClose) {
      clipsPlayerClose.addEventListener('click', () => closeInlineClipPlayer());
    }
    if (clipsRefreshBtn) {
      clipsRefreshBtn.addEventListener('click', () => loadChannelClips(true));
    }
    if (clipsSortSel) {
      clipsSortSel.addEventListener('change', () => loadChannelClips(false));
    }
    if (clipsSearchInput) {
      clipsSearchInput.addEventListener('input', () => {
        clearTimeout(clipsSearchTimer);
        clipsSearchTimer = setTimeout(() => loadChannelClips(false), 220);
      });
    }
    if (clipsCopyAllBtn) {
      clipsCopyAllBtn.addEventListener('click', async () => {
        const ok = await copyTextToClipboard(buildClipShareUrl(''));
        if (ok) {
          clipsCopyAllBtn.classList.add('is-copied');
          setTimeout(() => clipsCopyAllBtn.classList.remove('is-copied'), 1400);
        }
      });
    }
    if (clipsListEl) {
      clipsListEl.addEventListener('click', async (ev) => {
        const playBtn = ev.target && ev.target.closest ? ev.target.closest('[data-play-clip]') : null;
        if (playBtn) {
          const slug = playBtn.getAttribute('data-play-clip') || '';
          const clipObj = clipsData && Array.isArray(clipsData.clips)
            ? clipsData.clips.find((c) => String(c.slug) === slug)
            : null;
          if (clipObj) openInlineClipPlayer(clipObj);
          return;
        }
        const copyBtn = ev.target && ev.target.closest ? ev.target.closest('[data-copy-clip]') : null;
        if (copyBtn) {
          const slug = copyBtn.getAttribute('data-copy-clip') || '';
          const ok = await copyTextToClipboard(buildClipShareUrl(slug));
          if (ok) {
            copyBtn.classList.add('is-copied');
            copyBtn.textContent = 'Copied!';
            setTimeout(() => {
              copyBtn.classList.remove('is-copied');
              copyBtn.textContent = 'Copy Link';
            }, 1400);
          }
        }
      });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && clipsDrawer.classList.contains('is-open')) {
        setClipsDrawerOpen(false);
      }
    });

    // Auto-open & play if visited via a shared clip link (?clips=1&clip=<slug>)
    try {
      const sp = new URLSearchParams(window.location.search);
      const clipsParam = (sp.get('clips') || '').trim();
      const clipSlugParam = (sp.get('clip') || '').trim();
      if (clipsParam || clipSlugParam) {
        if (clipSlugParam) pendingClipSlug = clipSlugParam;
        setClipsDrawerOpen(true);
      }
    } catch (_) {}
  }

  /* ------------------------------------------------------------------------
     Fast Browser Parallel CDN Downloader & Time-Range Modal
     ------------------------------------------------------------------------ */
  const vodDlModal = document.getElementById('vod-download-modal');
  const vodDlTitle = document.getElementById('vod-download-modal-title');
  const vodDlSub = document.getElementById('vod-download-modal-sub');
  const vodDlCloseBtn = document.getElementById('vod-dl-close-btn');
  const vodDlModeFull = document.getElementById('vod-dl-mode-full');
  const vodDlModeRange = document.getElementById('vod-dl-mode-range');
  const vodDlRangeBox = document.getElementById('vod-dl-range-box');
  const vodDlStartInput = document.getElementById('vod-dl-start');
  const vodDlEndInput = document.getElementById('vod-dl-end');
  const vodDlQuickRow = document.getElementById('vod-dl-quick-row');
  const vodDlEstEl = document.getElementById('vod-dl-est');
  const vodDlProgWrap = document.getElementById('vod-dl-progress-wrap');
  const vodDlProgFill = document.getElementById('vod-dl-progress-fill');
  const vodDlProgText = document.getElementById('vod-dl-progress-text');
  const vodDlProgSpeed = document.getElementById('vod-dl-progress-speed');
  const vodDlErr = document.getElementById('vod-dl-error');
  const vodDlCdnBtn = document.getElementById('vod-dl-cdn-btn');
  const vodDlCancelBtn = document.getElementById('vod-dl-cancel-btn');

  let activeDlVod = null;
  let activeDlMode = 'full';
  let activeDlAbort = null;

  function parseHmsToSec(raw) {
    const clean = String(raw || '').trim();
    if (!clean) return NaN;
    if (/^\d+(\.\d+)?$/.test(clean)) return Number(clean);
    const parts = clean.split(':').map((p) => Number(p));
    if (parts.some((n) => !Number.isFinite(n) || n < 0)) return NaN;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return NaN;
  }

  function formatSecHms(sec) {
    const total = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(h)}:${pad(m)}:${pad(s)}`;
  }

  function formatBytesHuman(bytes) {
    const b = Number(bytes) || 0;
    if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`;
    if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
    return `${b} B`;
  }

  function getSelectedDlRange() {
    if (!activeDlVod) return { start: null, end: null, valid: false };
    const dur = Math.max(1, Number(activeDlVod.duration_sec) || 0);
    if (activeDlMode === 'full') {
      return { start: null, end: null, duration: dur, valid: true };
    }
    const s = parseHmsToSec(vodDlStartInput ? vodDlStartInput.value : '0');
    const e = parseHmsToSec(vodDlEndInput ? vodDlEndInput.value : '0');
    if (!Number.isFinite(s) || !Number.isFinite(e) || s < 0 || e <= s) {
      return { start: s, end: e, duration: 0, valid: false };
    }
    return { start: s, end: Math.min(dur || e, e), duration: Math.max(1, Math.min(dur || e, e) - s), valid: true };
  }

  function updateDlModalEstimate() {
    if (!activeDlVod) return;
    const rng = getSelectedDlRange();
    const totalDur = Math.max(1, Number(activeDlVod.duration_sec) || 1);
    const totalBytes = Number(activeDlVod.file_size_bytes) || Math.round(totalDur * 780000);
    const estBytes = rng.valid
      ? Math.round(totalBytes * Math.min(1, rng.duration / totalDur))
      : 0;

    if (vodDlEstEl) {
      if (!rng.valid) {
        vodDlEstEl.innerHTML = '<span>Enter a valid start &amp; end time (End must be after Start).</span>';
      } else {
        vodDlEstEl.innerHTML =
          `<span>Length: <strong>${escapeHtml(formatSecHms(rng.duration))}</strong></span>` +
          `<span>Est. size: <strong>~${escapeHtml(formatBytesHuman(estBytes))}</strong></span>`;
      }
    }

    if (vodDlCdnBtn && !activeDlAbort) {
      vodDlCdnBtn.disabled = !rng.valid;
    }
  }

  function setDlModalMode(mode) {
    activeDlMode = mode === 'range' ? 'range' : 'full';
    if (vodDlModeFull) {
      vodDlModeFull.classList.toggle('is-active', activeDlMode === 'full');
      vodDlModeFull.setAttribute('aria-selected', activeDlMode === 'full' ? 'true' : 'false');
    }
    if (vodDlModeRange) {
      vodDlModeRange.classList.toggle('is-active', activeDlMode === 'range');
      vodDlModeRange.setAttribute('aria-selected', activeDlMode === 'range' ? 'true' : 'false');
    }
    if (vodDlRangeBox) vodDlRangeBox.hidden = activeDlMode !== 'range';
    updateDlModalEstimate();
  }

  function closeVodDownloadModal() {
    if (activeDlAbort) {
      try { activeDlAbort.abort(); } catch (_) {}
      activeDlAbort = null;
    }
    if (vodDlModal) vodDlModal.hidden = true;
    activeDlVod = null;
  }

  function openVodDownloadModal(vod) {
    if (!vod || !vod.hls_url || !vodDlModal) return;
    activeDlVod = vod;
    if (vodDlTitle) vodDlTitle.textContent = 'Download VOD';
    if (vodDlSub) vodDlSub.textContent = vod.title || `VOD ${vod.vod_id}`;
    if (vodDlErr) { vodDlErr.hidden = true; vodDlErr.textContent = ''; }
    if (vodDlProgWrap) vodDlProgWrap.hidden = true;
    if (vodDlCancelBtn) vodDlCancelBtn.hidden = true;
    if (vodDlCdnBtn) { vodDlCdnBtn.disabled = false; vodDlCdnBtn.textContent = 'Fast CDN Download (.ts)'; }

    const dur = Math.max(60, Number(vod.duration_sec) || 3600);
    const curPos = (!state.isWatchingLive && String(state.activeVodId) === String(vod.vod_id) && activeVideoEl)
      ? Math.max(0, Math.floor(Number(activeVideoEl.currentTime) || 0))
      : 0;
    if (vodDlStartInput) vodDlStartInput.value = formatSecHms(curPos);
    if (vodDlEndInput) vodDlEndInput.value = formatSecHms(Math.min(dur, curPos + 300));

    if (vodDlQuickRow) {
      const chips = [];
      if (!state.isWatchingLive && String(state.activeVodId) === String(vod.vod_id) && activeVideoEl) {
        chips.push('<button type="button" class="dl-quick-chip" data-dl-quick="cur5">5 min from current time</button>');
      }
      const chaps = Array.isArray(vod.chapters) ? vod.chapters : [];
      chaps.slice(0, 5).forEach((ch, idx) => {
        const s = Math.max(0, Number(ch.start_sec) || 0);
        const nxt = chaps[idx + 1] ? Math.max(s + 60, Number(chaps[idx + 1].start_sec) || dur) : dur;
        const name = String(ch.game || ch.title || `Chapter ${idx + 1}`).slice(0, 26);
        chips.push(
          `<button type="button" class="dl-quick-chip" data-dl-start="${Math.floor(s)}" data-dl-end="${Math.ceil(nxt)}">${escapeHtml(name)}</button>`
        );
      });
      vodDlQuickRow.innerHTML = chips.join('');
    }

    setDlModalMode('full');
    vodDlModal.hidden = false;
  }

  async function startFastCdnDownload() {
    if (!activeDlVod || !activeDlVod.hls_url || activeDlAbort) return;
    const rng = getSelectedDlRange();
    if (!rng.valid) return;

    if (vodDlErr) { vodDlErr.hidden = true; vodDlErr.textContent = ''; }
    const safeBase = String(activeDlVod.title || `vod_${activeDlVod.vod_id}`)
      .replace(/[^A-Za-z0-9 _.-]+/g, '')
      .trim()
      .slice(0, 64) || `vod_${activeDlVod.vod_id}`;
    const rangeSuffix = activeDlMode === 'range'
      ? `_${formatSecHms(rng.start).replace(/:/g, '-')}_to_${formatSecHms(rng.end).replace(/:/g, '-')}`
      : '';
    const filename = `${safeBase}${rangeSuffix}.ts`;

    // Check File System Access API support for streaming large VODs directly to disk
    const hasPicker = typeof window.showSaveFilePicker === 'function';
    const totalDur = Math.max(1, Number(activeDlVod.duration_sec) || 1);
    const totalBytes = Number(activeDlVod.file_size_bytes) || Math.round(totalDur * 780000);
    const estBytes = Math.round(totalBytes * Math.min(1, rng.duration / totalDur));

    if (!hasPicker && estBytes > 1.2 * 1024 ** 3) {
      if (vodDlErr) {
        vodDlErr.hidden = false;
        vodDlErr.textContent =
          'Your browser does not support streaming multi-GB files directly to disk. Use Chrome, Edge, or Brave for full-VOD downloads, or pick a shorter Custom Time Range (under ~25 min).';
      }
      return;
    }

    let writable = null;
    if (hasPicker) {
      try {
        const handle = await window.showSaveFilePicker({
          suggestedName: filename,
          types: [{ description: 'MPEG-TS Video', accept: { 'video/mp2t': ['.ts'] } }],
        });
        writable = await handle.createWritable();
      } catch (err) {
        if (err && err.name === 'AbortError') return;
        writable = null;
      }
    }

    const controller = new AbortController();
    activeDlAbort = controller;
    if (vodDlCdnBtn) { vodDlCdnBtn.disabled = true; vodDlCdnBtn.textContent = 'Downloading...'; }
    if (vodDlCancelBtn) vodDlCancelBtn.hidden = false;
    if (vodDlProgWrap) vodDlProgWrap.hidden = false;
    if (vodDlProgFill) vodDlProgFill.style.width = '0%';
    if (vodDlProgText) vodDlProgText.textContent = 'Fetching playlist from CDN...';
    if (vodDlProgSpeed) vodDlProgSpeed.textContent = '';

    try {
      const m3u8Resp = await fetch(activeDlVod.hls_url, { signal: controller.signal });
      if (!m3u8Resp.ok) throw new Error(`Playlist HTTP ${m3u8Resp.status}`);
      const m3u8Text = await m3u8Resp.text();

      const segs = [];
      let curT = 0;
      let pendingDur = 0;
      for (const rawLine of m3u8Text.split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line) continue;
        if (line.startsWith('#EXTINF:')) {
          pendingDur = parseFloat(line.slice(8).split(',')[0]) || 0;
          continue;
        }
        if (line.startsWith('#')) continue;
        const absUrl = new URL(line, activeDlVod.hls_url).toString();
        const segEnd = curT + Math.max(0, pendingDur);
        if (activeDlMode === 'full' || (segEnd > rng.start && curT < rng.end)) {
          segs.push(absUrl);
        }
        curT = segEnd;
        pendingDur = 0;
      }
      if (!segs.length) throw new Error('No video segments found in selected range.');

      const CONCURRENCY = 6;
      const results = new Map();
      const blobChunks = writable ? null : [];
      let nextFetchIdx = 0;
      let nextWriteIdx = 0;
      let downloadedBytes = 0;
      let completedSegs = 0;
      const startedMs = performance.now();

      async function fetchWithRetry(url) {
        let lastErr = null;
        for (let attempt = 0; attempt < 3; attempt += 1) {
          try {
            const r = await fetch(url, { signal: controller.signal });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            return await r.arrayBuffer();
          } catch (e) {
            if (controller.signal.aborted) throw e;
            lastErr = e;
            await new Promise((res) => setTimeout(res, 350 * (attempt + 1)));
          }
        }
        throw lastErr || new Error('Segment download failed');
      }

      let flushPromise = Promise.resolve();
      function scheduleFlush() {
        flushPromise = flushPromise.then(async () => {
          while (results.has(nextWriteIdx)) {
            const buf = results.get(nextWriteIdx);
            results.delete(nextWriteIdx);
            nextWriteIdx += 1;
            if (writable) {
              await writable.write(buf);
            } else {
              blobChunks.push(buf);
            }
          }
        });
        return flushPromise;
      }

      async function worker() {
        while (!controller.signal.aborted) {
          // Keep memory bounded while disk writer catches up
          while (results.size >= CONCURRENCY * 2 && !controller.signal.aborted) {
            await new Promise((res) => setTimeout(res, 25));
          }
          const idx = nextFetchIdx;
          if (idx >= segs.length) return;
          nextFetchIdx += 1;
          const buf = await fetchWithRetry(segs[idx]);
          results.set(idx, buf);
          downloadedBytes += buf.byteLength;
          completedSegs += 1;

          const pct = Math.min(100, (completedSegs / segs.length) * 100);
          const elapsedSec = Math.max(0.25, (performance.now() - startedMs) / 1000);
          const mbps = downloadedBytes / (1024 * 1024) / elapsedSec;
          if (vodDlProgFill) vodDlProgFill.style.width = `${pct.toFixed(1)}%`;
          if (vodDlProgText) {
            vodDlProgText.textContent = `${pct.toFixed(1)}% (${formatBytesHuman(downloadedBytes)}) · ${completedSegs}/${segs.length} chunks`;
          }
          if (vodDlProgSpeed) vodDlProgSpeed.textContent = `${mbps.toFixed(1)} MB/s`;

          await scheduleFlush();
        }
      }

      await Promise.all(Array.from({ length: Math.min(CONCURRENCY, segs.length) }, () => worker()));
      await flushPromise;

      if (writable) {
        await writable.close();
        writable = null;
      } else if (blobChunks) {
        const blob = new Blob(blobChunks, { type: 'video/mp2t' });
        const objUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = objUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(objUrl), 60000);
      }

      if (vodDlProgText) {
        vodDlProgText.textContent = `Done! Saved ${formatBytesHuman(downloadedBytes)} directly from CDN.`;
      }
    } catch (err) {
      if (writable) {
        try { await writable.abort(); } catch (_) {}
      }
      if (!controller.signal.aborted && vodDlErr) {
        vodDlErr.hidden = false;
        vodDlErr.textContent = `Download error: ${(err && err.message) || 'failed'}. Please try again.`;
      } else if (vodDlProgText) {
        vodDlProgText.textContent = 'Download cancelled.';
      }
    } finally {
      activeDlAbort = null;
      if (vodDlCdnBtn) { vodDlCdnBtn.disabled = false; vodDlCdnBtn.textContent = 'Fast CDN Download (.ts)'; }
      if (vodDlCancelBtn) vodDlCancelBtn.hidden = true;
    }
  }

  if (vodDlCloseBtn) vodDlCloseBtn.addEventListener('click', closeVodDownloadModal);
  if (vodDlCancelBtn) {
    vodDlCancelBtn.addEventListener('click', () => {
      if (activeDlAbort) {
        try { activeDlAbort.abort(); } catch (_) {}
      }
    });
  }
  if (vodDlModal) {
    vodDlModal.addEventListener('click', (e) => {
      if (e.target === vodDlModal && !activeDlAbort) closeVodDownloadModal();
    });
  }
  if (vodDlModeFull) vodDlModeFull.addEventListener('click', () => setDlModalMode('full'));
  if (vodDlModeRange) vodDlModeRange.addEventListener('click', () => setDlModalMode('range'));
  if (vodDlStartInput) vodDlStartInput.addEventListener('input', updateDlModalEstimate);
  if (vodDlEndInput) vodDlEndInput.addEventListener('input', updateDlModalEstimate);
  if (vodDlCdnBtn) vodDlCdnBtn.addEventListener('click', startFastCdnDownload);
  if (vodDlQuickRow) {
    vodDlQuickRow.addEventListener('click', (ev) => {
      const chip = ev.target && ev.target.closest ? ev.target.closest('.dl-quick-chip') : null;
      if (!chip || !activeDlVod) return;
      if (chip.getAttribute('data-dl-quick') === 'cur5' && activeVideoEl) {
        const cur = Math.max(0, Math.floor(Number(activeVideoEl.currentTime) || 0));
        const dur = Math.max(cur + 60, Number(activeDlVod.duration_sec) || cur + 300);
        if (vodDlStartInput) vodDlStartInput.value = formatSecHms(cur);
        if (vodDlEndInput) vodDlEndInput.value = formatSecHms(Math.min(dur, cur + 300));
        updateDlModalEstimate();
        return;
      }
      const s = Number(chip.getAttribute('data-dl-start'));
      const e = Number(chip.getAttribute('data-dl-end'));
      if (Number.isFinite(s) && Number.isFinite(e)) {
        if (vodDlStartInput) vodDlStartInput.value = formatSecHms(s);
        if (vodDlEndInput) vodDlEndInput.value = formatSecHms(e);
        updateDlModalEstimate();
      }
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && vodDlModal && !vodDlModal.hidden && !activeDlAbort) {
      closeVodDownloadModal();
    }
  });

  updateHeaderAuthUi();
  bindEvents();
  loadThirdPartyEmotes();
  loadTwitchBadges();
  pollPipelineProgress();
  setInterval(pollPipelineProgress, 3000);
  (async () => {
    const route = parseInitialRoute();
    if (!route.vodId) {
      await pollTwitchLive();
    } else {
      pollTwitchLive();
    }
    await loadCatalog();
    setInterval(pollTwitchLive, 60000);
  })();
})();
