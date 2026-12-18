/* ==========================================================================
   HLO CAPTIONS — Moonshot Studio Customize & Word-Role Controller
   Wires Settings / Words (Normal, Pop, Hero) / Lines in #msCustomizeCard
   ========================================================================== */
(function () {
  if (window.__msStudioInit) return;
  window.__msStudioInit = true;

  const state = {
    wordsPerLine: 5,
    linesPerCaption: 1,
    punctuation: true,
    emojis: true,
    shadow: true,
    shadowColor: '#0F080A',
    lineSpacing: 102,
    wordSpacing: 15,
    activeRole: 'normal',
    roles: {
      normal: { color: '#E8FC06', size: 55, letterCase: 'sentence' },
      pop: { color: '#FBFBD6', size: 55, letterCase: 'sentence' },
      hero: { color: '#E8FC06', size: 55, letterCase: 'sentence' }
    }
  };
  window.msStudioState = state;

  // Sub-tab switching (Settings / Words / Lines)
  const tabBtns = document.querySelectorAll('#msCustomizeTabs [data-ms-ctab]');
  const panes = {
    settings: document.getElementById('msCtabSettings'),
    words: document.getElementById('msCtabWords'),
    lines: document.getElementById('msCtabLines')
  };

  tabBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.getAttribute('data-ms-ctab');
      tabBtns.forEach((b) => b.classList.toggle('active', b === btn));
      Object.keys(panes).forEach((k) => {
        if (panes[k]) panes[k].classList.toggle('hidden', k !== target);
      });
    });
  });

  // Steppers
  function bindStepper(decId, incId, valId, key, min, max) {
    const dec = document.getElementById(decId);
    const inc = document.getElementById(incId);
    const valEl = document.getElementById(valId);
    if (!dec || !inc || !valEl) return;
    dec.addEventListener('click', () => {
      state[key] = Math.max(min, state[key] - 1);
      valEl.textContent = String(state[key]);
    });
    inc.addEventListener('click', () => {
      state[key] = Math.min(max, state[key] + 1);
      valEl.textContent = String(state[key]);
    });
  }
  bindStepper('msWordsPerLineDec', 'msWordsPerLineInc', 'msWordsPerLineVal', 'wordsPerLine', 1, 10);
  bindStepper('msLinesPerCapDec', 'msLinesPerCapInc', 'msLinesPerCapVal', 'linesPerCaption', 1, 4);

  // On/Off toggles
  function bindToggle(id, key) {
    const btn = document.getElementById(id);
    if (!btn) return;
    btn.addEventListener('click', () => {
      state[key] = !state[key];
      btn.classList.toggle('active', state[key]);
      btn.textContent = state[key] ? 'On' : 'Off';
      btn.setAttribute('data-on', String(state[key]));
    });
  }
  bindToggle('msTogglePunctuation', 'punctuation');
  bindToggle('msToggleEmojis', 'emojis');
  bindToggle('msToggleShadow', 'shadow');

  // Word Role switching (Normal / Pop / Hero)
  const roleBtns = document.querySelectorAll('#msWordRoleTabs [data-ms-role]');
  const roleColor = document.getElementById('msRoleColor');
  const roleSize = document.getElementById('msRoleSize');
  const roleSizeVal = document.getElementById('msRoleSizeVal');
  const roleCase = document.getElementById('msRoleCase');

  function syncRoleInputs() {
    const r = state.roles[state.activeRole];
    if (roleColor) roleColor.value = r.color;
    if (roleSize) roleSize.value = String(r.size);
    if (roleSizeVal) roleSizeVal.textContent = String(r.size);
    if (roleCase) roleCase.value = r.letterCase;
  }

  roleBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      state.activeRole = btn.getAttribute('data-ms-role');
      roleBtns.forEach((b) => b.classList.toggle('active', b === btn));
      syncRoleInputs();
    });
  });

  if (roleColor) {
    roleColor.addEventListener('input', (e) => {
      state.roles[state.activeRole].color = e.target.value;
    });
  }
  if (roleSize) {
    roleSize.addEventListener('input', (e) => {
      const v = Number(e.target.value);
      state.roles[state.activeRole].size = v;
      if (roleSizeVal) roleSizeVal.textContent = String(v);
    });
  }
  if (roleCase) {
    roleCase.addEventListener('change', (e) => {
      state.roles[state.activeRole].letterCase = e.target.value;
    });
  }
  const roleEffect = document.getElementById('msRoleEffect');
  if (roleEffect) {
    roleEffect.addEventListener('change', (e) => {
      state.roles[state.activeRole].effect = e.target.value;
    });
  }
  const roleAnim = document.getElementById('msRoleAnim');
  if (roleAnim) {
    roleAnim.addEventListener('change', (e) => {
      state.roles[state.activeRole].anim = e.target.value;
    });
  }

  // Lines sliders
  function bindRange(id, valId, key) {
    const el = document.getElementById(id);
    const valEl = document.getElementById(valId);
    if (!el || !valEl) return;
    el.addEventListener('input', (e) => {
      state[key] = Number(e.target.value);
      valEl.textContent = String(state[key]);
    });
  }
  bindRange('msLineSpacing', 'msLineSpacingVal', 'lineSpacing');
  bindRange('msWordSpacing', 'msWordSpacingVal', 'wordSpacing');
  bindRange('msShadowOpacity', 'msShadowOpacityVal', 'shadowOpacity');
  bindRange('msShadowSoftness', 'msShadowSoftnessVal', 'shadowSoftness');
  bindRange('msShadowDistance', 'msShadowDistanceVal', 'shadowDistance');
  bindRange('msTransitionDur', 'msTransitionDurVal', 'transitionDuration');

  // Per-Line Controls (Apply scope + Line role)
  state.applyScope = 'this';
  state.lineRole = 'normal';
  const applyScopeEl = document.getElementById('msApplyScope');
  if (applyScopeEl) {
    applyScopeEl.addEventListener('change', (e) => {
      state.applyScope = e.target.value;
    });
  }
  const lineRoleBtns = document.querySelectorAll('#msLineRolePills [data-line-role]');
  lineRoleBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      state.lineRole = btn.getAttribute('data-line-role');
      lineRoleBtns.forEach((b) => b.classList.toggle('active', b === btn));
    });
  });

  // Wire #moonshotStudioDock .ms-dock-tab & #bottomNavBar to switch #drawerPanel .ms-panel cleanly
  const dockMap = {
    'auto-edit': 'panelAuto',
    auto: 'panelAuto',
    transcript: 'panelTranscript',
    captions: 'panelTranscript',
    templates: 'panelTemplates',
    style: 'panelTemplates',
    customize: 'panelCustomize',
    look: 'panelLook',
    voice: 'panelVoice',
    audio: 'panelAudio',
    broll: 'panelBroll',
    effects: 'panelEffects',
    graphics: 'panelGraphics',
    hook: 'panelHook',
    thumbnail: 'panelThumbnail',
    settings: 'panelSettings'
  };
  function switchStudioTab(key) {
    const targetId = dockMap[key];
    if (!targetId) return;
    document.querySelectorAll('#moonshotStudioDock .ms-dock-tab').forEach((b) => {
      b.classList.toggle('active', (b.getAttribute('data-ms-tab') || '').toLowerCase() === key);
    });
    document.querySelectorAll('#bottomNavBar button').forEach((b) => {
      b.classList.toggle('active', (b.getAttribute('data-ms-tab') || '').toLowerCase() === key);
    });
    // Only switch top-level drawer panels. Some older markup used .ms-panel
    // on the control card inside a panel, which hid its controls on every tab.
    document.querySelectorAll('#drawerContent > .ms-panel').forEach((p) => {
      const isTarget = p.id === targetId;
      p.hidden = !isTarget;
      if (isTarget) p.removeAttribute('hidden');
      p.classList.toggle('hidden', !isTarget);
      p.classList.toggle('active', isTarget);
      p.style.setProperty('display', isTarget ? 'block' : 'none', 'important');
    });
    const genSet = document.getElementById('settingsGeneral');
    if (genSet) {
      genSet.style.setProperty('display', key === 'settings' ? 'block' : 'none', 'important');
    }
    const titleEl = document.getElementById('drawerTitle');
    if (titleEl) {
      const labels = {
        transcript: '📝 Captions',
        templates: 'Templates',
        customize: '🎛️ Customize',
        look: '✨ Look',
        voice: '🎙️ Voice',
        audio: '🎵 Audio',
        broll: '🎬 B-roll',
        effects: '⚡ Effects',
        graphics: '🖼️ Graphics',
        hook: '🪝 Hook',
        thumbnail: '🖼️ Thumbnail',
        settings: '⚙️ Settings'
      };
      if (labels[key]) titleEl.textContent = labels[key];
    }
    const edBody = document.getElementById('editorBody');
    const drawer = document.getElementById('drawerPanel');
    if (edBody) edBody.classList.add('drawer-open');
    if (drawer) drawer.classList.remove('collapsed');
  }

  document.querySelectorAll('#moonshotStudioDock .ms-dock-tab').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      switchStudioTab((btn.getAttribute('data-ms-tab') || '').toLowerCase());
    });
  });

  // Ensure clicking any #bottomNavBar button reopens #drawerPanel and switches tab cleanly
  document.querySelectorAll('#bottomNavBar button').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      switchStudioTab((btn.getAttribute('data-ms-tab') || '').toLowerCase());
    });
  });

  // Initialize Templates tab visibly on load so drawer body is never empty
  if (document.getElementById('panelTemplates')) {
    switchStudioTab('templates');
  }

  // Standalone /editor-preview route: open #viewEditor immediately with sample state
  if (window.location.pathname === '/editor-preview') {
    const up = document.getElementById('viewUpload');
    const ed = document.getElementById('viewEditor');
    if (up) { up.classList.add('hidden'); up.classList.remove('active'); }
    if (ed) { ed.classList.remove('hidden'); ed.classList.add('active'); }
    const lane = document.getElementById('timelineLane');
    if (lane && !lane.children.length) {
      lane.innerHTML = '<div class="timeline-block active">Zaya sapne</div><div class="timeline-block">Jaya apne</div><div class="timeline-block">Chahte hain</div>';
    }
  }
})();
