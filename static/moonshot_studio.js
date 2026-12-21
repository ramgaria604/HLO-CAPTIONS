/* ==========================================================================
   HLO CAPTIONS — Moonshot Studio Customize & Word-Role Controller
   Wires Settings / Words (Normal, Pop, Hero) / Lines in #msCustomizeCard
   ========================================================================== */
(function () {
  if (window.__msStudioInit) return;
  window.__msStudioInit = true;

  const state = { activeSettingsTab: 'settings' };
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
      tabBtns.forEach((b) => {
        const selected = b === btn;
        b.classList.toggle('active', selected);
        b.setAttribute('aria-selected', String(selected));
        b.tabIndex = selected ? 0 : -1;
      });
      Object.keys(panes).forEach((k) => {
        if (!panes[k]) return;
        const selected = k === target;
        panes[k].classList.toggle('hidden', !selected);
        panes[k].hidden = !selected;
      });
      state.activeSettingsTab = target;
    });
    btn.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const tabs = Array.from(tabBtns);
      const current = tabs.indexOf(btn);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
        (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      tabs[next]?.click();
      tabs[next]?.focus();
    });
  });

  function captureStyleHistory(input, label) {
    let captured = false;
    const begin = () => {
      if (!captured) window.beginStudioCaptionEdit?.(label);
      captured = true;
    };
    input.addEventListener('pointerdown', begin);
    input.addEventListener('keydown', begin);
    input.addEventListener('change', () => { captured = false; });
  }

  function bindRange(id, outputId, option, convert, format, label) {
    const input = document.getElementById(id);
    const output = document.getElementById(outputId);
    if (!input || !output) return;
    captureStyleHistory(input, label);
    input.addEventListener('input', () => {
      const raw = Number(input.value);
      const shown = format(raw);
      output.value = shown;
      output.textContent = shown;
      window.setStudioCaptionOption?.(option, convert(raw));
    });
  }
  bindRange('msCaptionScale', 'msCaptionScaleValue', 'fontScale', v => v / 100, v => `${v}%`, 'Adjust caption size');
  bindRange('msLineSpacing', 'msLineSpacingValue', 'lineSpacing', v => v * 1.2 / 100, v => `${v}%`, 'Adjust line spacing');
  bindRange('msLetterSpacing', 'msLetterSpacingValue', 'letterSpacing', v => v / 100, v => `${v}%`, 'Adjust letter spacing');

  [['msCaptionBaseColor', 'baseColor'], ['msCaptionAccentColor', 'highlightColor']].forEach(([id, option]) => {
    const input = document.getElementById(id);
    if (!input) return;
    captureStyleHistory(input, 'Change caption color');
    input.addEventListener('input', () => window.setStudioCaptionOption?.(option, input.value));
  });

  const fontInput = document.getElementById('msCaptionFont');
  fontInput?.addEventListener('change', () => {
    window.beginStudioCaptionEdit?.('Change caption font');
    window.setCaptionFont?.(fontInput.value);
  });
  const caseInput = document.getElementById('msCaptionCase');
  caseInput?.addEventListener('change', () => {
    window.beginStudioCaptionEdit?.('Change caption case');
    window.setCaptionCase?.(caseInput.value);
  });
  const groupingInput = document.getElementById('msCaptionGrouping');
  groupingInput?.addEventListener('change', () => {
    window.beginStudioCaptionEdit?.('Change caption grouping');
    window.setStudioCaptionGrouping?.(groupingInput.value);
  });

  function syncCoreSettings() {
    const options = window.getStudioCaptionOptions?.();
    if (!options) return;
    const scalePct = Math.max(60, Math.min(160, Math.round(options.fontScale * 100)));
    const linePct = Math.max(80, Math.min(160, Math.round(options.lineSpacing / 1.2 * 100)));
    const letterPct = Math.max(-6, Math.min(24, Math.round(options.letterSpacing * 100)));
    const scale = document.getElementById('msCaptionScale');
    const scaleValue = document.getElementById('msCaptionScaleValue');
    if (scale) scale.value = String(scalePct);
    if (scaleValue) { scaleValue.value = `${scalePct}%`; scaleValue.textContent = scaleValue.value; }
    const base = document.getElementById('msCaptionBaseColor');
    const accent = document.getElementById('msCaptionAccentColor');
    if (base && /^#[0-9a-f]{6}$/i.test(options.baseColor)) base.value = options.baseColor;
    if (accent && /^#[0-9a-f]{6}$/i.test(options.highlightColor)) accent.value = options.highlightColor;
    if (fontInput) fontInput.value = Array.from(fontInput.options).some(o => o.value === options.fontFamily) ? options.fontFamily : 'Poppins';
    if (caseInput) caseInput.value = ['normal', 'none'].includes(options.textCase) ? 'asIs' : options.textCase;
    if (groupingInput) {
      groupingInput.disabled = !options.hasWordTimings;
      groupingInput.value = options.chunkMode;
    }
    const line = document.getElementById('msLineSpacing');
    const lineValue = document.getElementById('msLineSpacingValue');
    if (line) line.value = String(linePct);
    if (lineValue) { lineValue.value = `${linePct}%`; lineValue.textContent = lineValue.value; }
    const letter = document.getElementById('msLetterSpacing');
    const letterValue = document.getElementById('msLetterSpacingValue');
    if (letter) letter.value = String(letterPct);
    if (letterValue) { letterValue.value = `${letterPct}%`; letterValue.textContent = letterValue.value; }
    const placement = document.getElementById('msPlacementStatus');
    if (placement) placement.textContent = options.behindPerson ? 'Behind-person style active' : 'Standard template placement';
  }
  window.syncStudioSettingsControls = syncCoreSettings;

  document.querySelectorAll('#transcriptSubtabs [data-subtab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.getAttribute('data-subtab');
      document.querySelectorAll('#transcriptSubtabs [data-subtab]').forEach((tab) => {
        const selected = tab === btn;
        tab.classList.toggle('active', selected);
        tab.setAttribute('aria-selected', String(selected));
      });
      [['transcript', 'subpanelTranscript'], ['script', 'subpanelScript']].forEach(([key, id]) => {
        const pane = document.getElementById(id);
        if (!pane) return;
        const selected = key === target;
        pane.style.display = selected ? 'block' : 'none';
        pane.hidden = !selected;
      });
    });
  });

  // Keep one source of truth for tab changes: the main app's dock-tab handler.
  // The phone navigation forwards taps to that handler instead of maintaining
  // a second, competing panel visibility state.
  function syncStudioNavigation(key) {
    document.querySelectorAll('#moonshotStudioDock .ms-dock-tab').forEach((b) => {
      b.classList.toggle('active', (b.getAttribute('data-ms-tab') || '').toLowerCase() === key);
    });
    const phoneKey = key === 'style' ? 'templates' : key;
    document.querySelectorAll('#bottomNavBar button').forEach((b) => {
      const selected = (b.getAttribute('data-ms-tab') || '').toLowerCase() === phoneKey;
      b.classList.toggle('active', selected);
      b.setAttribute('aria-pressed', String(selected));
    });
  }

  function activateStudioTab(key) {
    const targetKey = key === 'templates' ? 'style' : key;
    const dockTab = Array.from(document.querySelectorAll('#moonshotStudioDock .ms-dock-tab'))
      .find((btn) => (btn.getAttribute('data-ms-tab') || '').toLowerCase() === targetKey);
    if (dockTab) dockTab.click();
  }

  document.getElementById('msOpenCaptionsFromLayout')?.addEventListener('click', () => activateStudioTab('transcript'));

  document.querySelectorAll('#moonshotStudioDock .ms-dock-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      syncStudioNavigation((btn.getAttribute('data-ms-tab') || '').toLowerCase());
      if (btn.getAttribute('data-ms-tab') === 'customize') syncCoreSettings();
    });
  });

  // Forward phone-tab taps through the dock's canonical handler.
  document.querySelectorAll('#bottomNavBar button').forEach((btn) => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      activateStudioTab((btn.getAttribute('data-ms-tab') || '').toLowerCase());
    });
  });

  // Initialize Templates tab visibly on load so drawer body is never empty
  if (document.getElementById('panelTemplates')) {
    activateStudioTab('templates');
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
