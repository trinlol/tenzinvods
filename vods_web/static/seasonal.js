/* Seasonal theme:
 * - Dec 1 through Dec 27 (inclusive): light smooth background snow + snow cap sitting on box edges
 * - Dec 28 through Jan 3 (inclusive): subtle background New Year fireworks
 * Includes a persistent on/off toggle button in the top bar.
 * Preview anytime with ?holiday=christmas, ?holiday=newyear, or ?holiday=none
 */
(() => {
  'use strict';

  const STORAGE_KEY = 'vods_holiday_fx_off_v1';

  function detectHolidayMode() {
    try {
      const params = new URLSearchParams(window.location.search);
      const override = (params.get('holiday') || '').trim().toLowerCase();
      if (override === 'christmas' || override === 'xmas') return 'christmas';
      if (override === 'newyear' || override === 'ny' || override === 'fireworks') return 'newyear';
      if (override === 'none' || override === 'off') return '';
    } catch (_) {}

    const now = new Date();
    const month = now.getMonth() + 1; // 1..12
    const day = now.getDate();        // 1..31

    if (month === 12 && day <= 27) return 'christmas';
    if ((month === 12 && day >= 28) || (month === 1 && day <= 3)) return 'newyear';
    return '';
  }

  function isUserDisabled() {
    try {
      return window.localStorage.getItem(STORAGE_KEY) === '1';
    } catch (_) {
      return false;
    }
  }

  function setUserDisabled(disabled) {
    try {
      window.localStorage.setItem(STORAGE_KEY, disabled ? '1' : '0');
    } catch (_) {}
  }

  function createBgCanvas() {
    const canvas = document.createElement('canvas');
    canvas.className = 'holiday-bg-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    document.body.insertBefore(canvas, document.body.firstChild);

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(1, window.innerWidth);
      const h = Math.max(1, window.innerHeight);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const ctx = canvas.getContext('2d');
      if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { w, h, ctx };
    }

    return { canvas, resize };
  }

  function startSnowEngine(reducedMotion) {
    const { canvas, resize } = createBgCanvas();
    let dims = resize();
    const onResize = () => { dims = resize(); };
    window.addEventListener('resize', onResize);

    if (reducedMotion) {
      // Render a calm static dusting of soft snowflakes
      const { w, h, ctx } = dims;
      if (ctx) {
        for (let i = 0; i < 36; i += 1) {
          const x = Math.random() * w;
          const y = Math.random() * h;
          const r = 1 + Math.random() * 1.8;
          ctx.beginPath();
          ctx.arc(x, y, r, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(235, 245, 255, ${(0.12 + Math.random() * 0.2).toFixed(3)})`;
          ctx.fill();
        }
      }
      return () => {
        window.removeEventListener('resize', onResize);
        canvas.remove();
      };
    }

    // Light, smooth multi-depth snow
    const count = window.innerWidth < 700 ? 34 : 58;
    const flakes = [];
    for (let i = 0; i < count; i += 1) {
      const depth = Math.random(); // 0 = far/tiny/slow, 1 = closer/larger/slightly faster
      flakes.push({
        x: Math.random() * dims.w,
        y: Math.random() * dims.h,
        r: 0.9 + depth * 1.8,
        vy: 0.22 + depth * 0.48,
        driftAmp: 0.14 + depth * 0.24,
        driftSpeed: 0.008 + Math.random() * 0.012,
        phase: Math.random() * Math.PI * 2,
        alpha: 0.14 + depth * 0.28,
      });
    }

    let rafId = 0;
    let lastTs = performance.now();
    function tick(now) {
      rafId = requestAnimationFrame(tick);
      if (document.hidden || !dims.ctx) return;
      const dt = Math.min(40, now - lastTs) / 16.67;
      lastTs = now;
      const { w, h, ctx } = dims;
      ctx.clearRect(0, 0, w, h);

      for (let i = 0; i < flakes.length; i += 1) {
        const f = flakes[i];
        f.phase += f.driftSpeed * dt;
        f.y += f.vy * dt;
        f.x += Math.sin(f.phase) * f.driftAmp * dt;

        if (f.y > h + 6) {
          f.y = -6;
          f.x = Math.random() * w;
        }
        if (f.x < -8) f.x = w + 6;
        if (f.x > w + 8) f.x = -6;

        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(235, 245, 255, ${f.alpha.toFixed(3)})`;
        ctx.fill();
      }
    }
    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('resize', onResize);
      canvas.remove();
    };
  }

  function startFireworksEngine(reducedMotion) {
    if (reducedMotion) return () => {};
    const { canvas, resize } = createBgCanvas();
    let dims = resize();
    const onResize = () => { dims = resize(); };
    window.addEventListener('resize', onResize);

    const palettes = [
      ['#fde68a', '#fef3c7', '#f59e0b'],
      ['#fda4af', '#ffe4e6', '#fb7185'],
      ['#93c5fd', '#dbeafe', '#60a5fa'],
      ['#ddd6fe', '#f5f3ff', '#a78bfa'],
      ['#a7f3d0', '#ecfdf5', '#34d399'],
    ];

    const sparks = [];
    let nextBurstAt = performance.now() + 450;

    function spawnBurst(w, h) {
      // Favor upper-half & subtle side margins so bursts feel soft and ambient
      const cx = w * (0.08 + Math.random() * 0.84);
      const cy = h * (0.08 + Math.random() * 0.42);
      const pal = palettes[Math.floor(Math.random() * palettes.length)];
      const count = 18 + Math.floor(Math.random() * 12);
      for (let i = 0; i < count; i += 1) {
        const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.22;
        const speed = 0.8 + Math.random() * 1.9;
        sparks.push({
          x: cx,
          y: cy,
          px: cx,
          py: cy,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          life: 1,
          decay: 0.011 + Math.random() * 0.01,
          color: pal[i % pal.length],
          r: 1.0 + Math.random() * 1.1,
        });
      }
    }

    let rafId = 0;
    let lastTs = performance.now();
    function tick(now) {
      rafId = requestAnimationFrame(tick);
      if (document.hidden || !dims.ctx) return;
      const dt = Math.min(40, now - lastTs) / 16.67;
      lastTs = now;
      const { w, h, ctx } = dims;

      if (now >= nextBurstAt && sparks.length < 140) {
        spawnBurst(w, h);
        nextBurstAt = now + 1400 + Math.random() * 1800;
      }

      ctx.clearRect(0, 0, w, h);

      for (let i = sparks.length - 1; i >= 0; i -= 1) {
        const s = sparks[i];
        s.px = s.x;
        s.py = s.y;
        s.x += s.vx * dt;
        s.y += s.vy * dt;
        s.vx *= Math.pow(0.965, dt);
        s.vy = s.vy * Math.pow(0.965, dt) + 0.022 * dt;
        s.life -= s.decay * dt;

        if (s.life <= 0) {
          sparks.splice(i, 1);
          continue;
        }

        const alpha = Math.max(0, Math.min(1, s.life * 0.55));
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = s.color;
        ctx.lineWidth = s.r;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(s.px, s.py);
        ctx.lineTo(s.x, s.y);
        ctx.stroke();

        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(s.x, s.y, s.r * 0.85, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }
    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('resize', onResize);
      canvas.remove();
    };
  }

  function mountToggleButton(mode, enabled, onToggle) {
    const headerInner = document.querySelector('.header-inner');
    if (!headerInner) return null;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'holiday-fx-toggle';
    btn.className = 'holiday-toggle-btn';

    const iconSvg = mode === 'christmas'
      ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M12 2v20M2 12h20M4.93 4.93l14.14 14.14M19.07 4.93 4.93 19.07M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5M4.5 9.5 7 12l-2.5 2.5M19.5 9.5 17 12l2.5 2.5"/></svg>'
      : '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2 14.2 8.8 21 11l-6.8 2.2L12 20l-2.2-6.8L3 11l6.8-2.2L12 2zm7 13 1 3 3 1-3 1-1 3-1-3-3-1 3-1 1-3z"/></svg>';

    const label = mode === 'christmas' ? 'Snow' : 'Fireworks';

    function syncVisual(isOn) {
      btn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
      btn.classList.toggle('is-active', isOn);
      btn.title = isOn ? `Turn ${label.toLowerCase()} off` : `Turn ${label.toLowerCase()} on`;
      btn.innerHTML = `${iconSvg}<span>${label}</span>`;
    }

    syncVisual(enabled);
    btn.addEventListener('click', () => {
      const next = onToggle();
      syncVisual(next);
    });

    // Place cleanly inside the right header slot without breaking the 3-column grid
    const authSlot = headerInner.querySelector('#header-twitch-auth');
    if (authSlot) {
      authSlot.insertBefore(btn, authSlot.firstChild);
    } else {
      const lastEl = headerInner.lastElementChild;
      if (lastEl && !lastEl.classList.contains('header-socials')) {
        const wrap = document.createElement('div');
        wrap.className = 'header-right-group';
        headerInner.insertBefore(wrap, lastEl);
        wrap.appendChild(btn);
        wrap.appendChild(lastEl);
      } else {
        headerInner.appendChild(btn);
      }
    }

    return btn;
  }

  function init() {
    const mode = detectHolidayMode();
    if (!mode) return;

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let enabled = !isUserDisabled();
    let stopEngine = null;

    function applyState() {
      if (stopEngine) {
        stopEngine();
        stopEngine = null;
      }
      document.body.classList.toggle('is-holiday-christmas', enabled && mode === 'christmas');
      document.body.classList.toggle('is-holiday-newyear', enabled && mode === 'newyear');

      if (!enabled) return;
      if (mode === 'christmas') {
        stopEngine = startSnowEngine(reducedMotion);
      } else if (mode === 'newyear') {
        stopEngine = startFireworksEngine(reducedMotion);
      }
    }

    mountToggleButton(mode, enabled, () => {
      enabled = !enabled;
      setUserDisabled(!enabled);
      applyState();
      return enabled;
    });

    applyState();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
