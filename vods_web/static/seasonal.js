/* Seasonal cosy title theme:
 * - Dec 1 through Dec 27 (inclusive): soft fairy lights + gentle snow
 * - Dec 28 through Jan 3 (inclusive): soft New Year fireworks
 * Preview anytime with ?holiday=christmas, ?holiday=newyear, or ?holiday=none
 */
(() => {
  'use strict';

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

  function createTitleCanvas(titleEl, padX, padY) {
    const canvas = document.createElement('canvas');
    canvas.className = 'title-holiday-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    canvas.style.left = `${-padX}px`;
    canvas.style.top = `${-padY}px`;
    canvas.style.width = `calc(100% + ${padX * 2}px)`;
    canvas.style.height = `calc(100% + ${padY * 2}px)`;
    titleEl.appendChild(canvas);

    function resize() {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = Math.max(1, Math.round(rect.width));
      const h = Math.max(1, Math.round(rect.height));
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

  function mountChristmas(titleEl, reducedMotion) {
    titleEl.classList.add('is-holiday-christmas');

    // Delicate warm fairy-light strand perched softly along the top of the title
    const lights = document.createElement('span');
    lights.className = 'title-xmas-lights';
    lights.setAttribute('aria-hidden', 'true');
    lights.innerHTML =
      '<svg viewBox="0 0 220 18" preserveAspectRatio="none" focusable="false">' +
      '<path class="xmas-wire" d="M2 3 Q 38 11, 74 4 T 146 5 T 218 3" fill="none" />' +
      '<circle class="xmas-bulb b1" cx="18" cy="6.5" r="2.2" />' +
      '<circle class="xmas-bulb b2" cx="48" cy="8.2" r="2.2" />' +
      '<circle class="xmas-bulb b3" cx="80" cy="4.8" r="2.2" />' +
      '<circle class="xmas-bulb b4" cx="112" cy="8.0" r="2.2" />' +
      '<circle class="xmas-bulb b5" cx="144" cy="5.5" r="2.2" />' +
      '<circle class="xmas-bulb b6" cx="176" cy="8.2" r="2.2" />' +
      '<circle class="xmas-bulb b7" cx="204" cy="5.2" r="2.2" />' +
      '</svg>';
    titleEl.appendChild(lights);

    if (reducedMotion) return;

    const { resize } = createTitleCanvas(titleEl, 14, 10);
    let dims = resize();
    window.addEventListener('resize', () => { dims = resize(); });

    const flakes = [];
    const flakeCount = 20;
    for (let i = 0; i < flakeCount; i += 1) {
      flakes.push({
        x: Math.random() * dims.w,
        y: Math.random() * dims.h,
        r: 0.7 + Math.random() * 1.35,
        vy: 0.14 + Math.random() * 0.22,
        vx: (Math.random() - 0.5) * 0.12,
        phase: Math.random() * Math.PI * 2,
        alpha: 0.22 + Math.random() * 0.42,
      });
    }

    let lastTs = performance.now();
    function tick(now) {
      requestAnimationFrame(tick);
      if (document.hidden || !dims.ctx) return;
      const dt = Math.min(40, now - lastTs) / 16.67;
      lastTs = now;
      const { w, h, ctx } = dims;
      ctx.clearRect(0, 0, w, h);

      for (let i = 0; i < flakes.length; i += 1) {
        const f = flakes[i];
        f.phase += 0.018 * dt;
        f.y += f.vy * dt;
        f.x += (f.vx + Math.sin(f.phase) * 0.14) * dt;

        if (f.y > h + 3) {
          f.y = -3;
          f.x = Math.random() * w;
        }
        if (f.x < -4) f.x = w + 3;
        if (f.x > w + 4) f.x = -3;

        // Soft fade near top & bottom edges
        const edgeFade = Math.min(1, Math.max(0, Math.min(f.y / 8, (h - f.y) / 8)));
        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(244, 248, 255, ${(f.alpha * edgeFade).toFixed(3)})`;
        ctx.fill();
      }
    }
    requestAnimationFrame(tick);
  }

  function mountNewYear(titleEl, reducedMotion) {
    titleEl.classList.add('is-holiday-newyear');
    if (reducedMotion) return;

    const { resize } = createTitleCanvas(titleEl, 24, 12);
    let dims = resize();
    window.addEventListener('resize', () => { dims = resize(); });

    const palettes = [
      ['#fde68a', '#fef3c7', '#f59e0b'], // champagne gold
      ['#fda4af', '#ffe4e6', '#fb7185'], // soft rose
      ['#93c5fd', '#dbeafe', '#60a5fa'], // midnight ice
      ['#ddd6fe', '#f5f3ff', '#a78bfa'], // soft violet
      ['#a7f3d0', '#ecfdf5', '#34d399'], // soft mint
    ];

    const sparks = [];
    let nextBurstAt = performance.now() + 350;

    function spawnBurst(w, h) {
      const cx = 18 + Math.random() * Math.max(20, w - 36);
      const cy = 10 + Math.random() * Math.max(12, h - 22);
      const pal = palettes[Math.floor(Math.random() * palettes.length)];
      const count = 12 + Math.floor(Math.random() * 8);
      for (let i = 0; i < count; i += 1) {
        const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.25;
        const speed = 0.45 + Math.random() * 0.85;
        sparks.push({
          x: cx,
          y: cy,
          px: cx,
          py: cy,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          life: 1,
          decay: 0.015 + Math.random() * 0.014,
          color: pal[i % pal.length],
          r: 0.9 + Math.random() * 0.85,
        });
      }
    }

    let lastTs = performance.now();
    function tick(now) {
      requestAnimationFrame(tick);
      if (document.hidden || !dims.ctx) return;
      const dt = Math.min(40, now - lastTs) / 16.67;
      lastTs = now;
      const { w, h, ctx } = dims;

      if (now >= nextBurstAt && sparks.length < 90) {
        spawnBurst(w, h);
        nextBurstAt = now + 1150 + Math.random() * 1450;
      }

      ctx.clearRect(0, 0, w, h);

      for (let i = sparks.length - 1; i >= 0; i -= 1) {
        const s = sparks[i];
        s.px = s.x;
        s.py = s.y;
        s.x += s.vx * dt;
        s.y += s.vy * dt;
        s.vx *= Math.pow(0.96, dt);
        s.vy = s.vy * Math.pow(0.96, dt) + 0.014 * dt;
        s.life -= s.decay * dt;

        if (s.life <= 0) {
          sparks.splice(i, 1);
          continue;
        }

        const alpha = Math.max(0, Math.min(1, s.life * 0.85));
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
    requestAnimationFrame(tick);
  }

  function init() {
    const mode = detectHolidayMode();
    if (!mode) return;
    const titleEl = document.querySelector('.site-title');
    if (!titleEl) return;

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (mode === 'christmas') {
      mountChristmas(titleEl, reducedMotion);
    } else if (mode === 'newyear') {
      mountNewYear(titleEl, reducedMotion);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
