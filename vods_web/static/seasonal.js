/* Seasonal themes with automatic calendar scheduling:
 * - New Year:         Dec 28 - Jan 3   (?holiday=newyear)
 * - Valentine's Day:  Feb 14           (?holiday=valentines)
 * - St. Patrick's:    Mar 17           (?holiday=stpatricks)
 * - 4th of July:      Jul 4            (?holiday=july4)
 * - Summer:           Jun 21 - Aug 31  (?holiday=summer)  [except Jul 4]
 * - Halloween:        Oct 31           (?holiday=halloween)
 * - Christmas:        Dec 1 - Dec 27   (?holiday=christmas)
 * Disable preview:    ?holiday=none
 */
(() => {
  'use strict';

  const THEME_CLASSES = {
    christmas: 'is-holiday-christmas',
    newyear: 'is-holiday-newyear',
    valentines: 'is-holiday-valentines',
    stpatricks: 'is-holiday-stpatricks',
    summer: 'is-holiday-summer',
    july4: 'is-holiday-july4',
    halloween: 'is-holiday-halloween',
  };

  function detectHolidayMode() {
    try {
      const params = new URLSearchParams(window.location.search);
      const override = (params.get('holiday') || '').trim().toLowerCase();
      const aliases = {
        christmas: 'christmas',
        xmas: 'christmas',
        newyear: 'newyear',
        ny: 'newyear',
        valentines: 'valentines',
        valentine: 'valentines',
        vday: 'valentines',
        stpatricks: 'stpatricks',
        stpatrick: 'stpatricks',
        patrick: 'stpatricks',
        clover: 'stpatricks',
        july4: 'july4',
        '4thjuly': 'july4',
        fourth: 'july4',
        summer: 'summer',
        halloween: 'halloween',
        spooky: 'halloween',
        none: '',
        off: '',
      };
      if (Object.prototype.hasOwnProperty.call(aliases, override)) {
        return aliases[override];
      }
    } catch (_) {}

    const now = new Date();
    const month = now.getMonth() + 1; // 1..12
    const day = now.getDate();        // 1..31

    if (month === 12 && day <= 27) return 'christmas';
    if ((month === 12 && day >= 28) || (month === 1 && day <= 3)) return 'newyear';
    if (month === 2 && day === 14) return 'valentines';
    if (month === 3 && day === 17) return 'stpatricks';
    if (month === 7 && day === 4) return 'july4';
    if ((month === 6 && day >= 21) || month === 7 || month === 8) return 'summer';
    if (month === 10 && day === 31) return 'halloween';
    return '';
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

  function runCanvasLoop(setupFn) {
    const { canvas, resize } = createBgCanvas();
    let dims = resize();
    const onResize = () => { dims = resize(); };
    window.addEventListener('resize', onResize);

    const step = setupFn(() => dims);
    let rafId = 0;
    let lastTs = performance.now();

    function tick(now) {
      rafId = requestAnimationFrame(tick);
      if (document.hidden || !dims.ctx) return;
      const dt = Math.min(40, now - lastTs) / 16.67;
      lastTs = now;
      step(dims, dt, now);
    }
    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener('resize', onResize);
      canvas.remove();
    };
  }

  /* 1. Christmas: light, smooth multi-depth snow */
  function startSnowEngine(reducedMotion) {
    if (reducedMotion) {
      const { canvas, resize } = createBgCanvas();
      const { w, h, ctx } = resize();
      if (ctx) {
        for (let i = 0; i < 36; i += 1) {
          ctx.beginPath();
          ctx.arc(Math.random() * w, Math.random() * h, 1 + Math.random() * 1.8, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(235, 245, 255, ${(0.12 + Math.random() * 0.2).toFixed(3)})`;
          ctx.fill();
        }
      }
      return () => canvas.remove();
    }

    return runCanvasLoop((getDims) => {
      const { w, h } = getDims();
      const count = w < 700 ? 34 : 58;
      const flakes = Array.from({ length: count }, () => {
        const depth = Math.random();
        return {
          x: Math.random() * w,
          y: Math.random() * h,
          r: 0.9 + depth * 1.8,
          vy: 0.22 + depth * 0.48,
          driftAmp: 0.14 + depth * 0.24,
          driftSpeed: 0.008 + Math.random() * 0.012,
          phase: Math.random() * Math.PI * 2,
          alpha: 0.14 + depth * 0.28,
        };
      });

      return ({ w: cw, h: ch, ctx }, dt) => {
        ctx.clearRect(0, 0, cw, ch);
        for (let i = 0; i < flakes.length; i += 1) {
          const f = flakes[i];
          f.phase += f.driftSpeed * dt;
          f.y += f.vy * dt;
          f.x += Math.sin(f.phase) * f.driftAmp * dt;
          if (f.y > ch + 6) { f.y = -6; f.x = Math.random() * cw; }
          if (f.x < -8) f.x = cw + 6;
          if (f.x > cw + 8) f.x = -6;
          ctx.beginPath();
          ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(235, 245, 255, ${f.alpha.toFixed(3)})`;
          ctx.fill();
        }
      };
    });
  }

  /* 2. Fireworks engine (shared by New Year & 4th of July with rising rockets + double-ring bursts) */
  function startFireworksEngine(reducedMotion, palettes) {
    if (reducedMotion) return () => {};
    return runCanvasLoop((getDims) => {
      const { w: initW, h: initH } = getDims();
      const rockets = [];
      const sparks = [];
      const stars = Array.from({ length: initW < 700 ? 22 : 42 }, () => ({
        x: Math.random() * initW,
        y: Math.random() * Math.max(120, initH * 0.55),
        r: 0.6 + Math.random() * 1.1,
        phase: Math.random() * Math.PI * 2,
        speed: 0.02 + Math.random() * 0.025,
      }));
      let nextLaunchAt = performance.now() + 300;

      function spawnBurst(cx, cy, pal) {
        const count = 24 + Math.floor(Math.random() * 14);
        for (let i = 0; i < count; i += 1) {
          const angle = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.18;
          const speed = 1.0 + Math.random() * 2.2;
          sparks.push({
            x: cx, y: cy, px: cx, py: cy,
            vx: Math.cos(angle) * speed,
            vy: Math.sin(angle) * speed,
            life: 1,
            decay: 0.01 + Math.random() * 0.009,
            color: pal[i % pal.length],
            r: 1.1 + Math.random() * 1.1,
            twinkle: Math.random() > 0.45,
          });
        }
        // Inner core ring
        const inner = 10;
        for (let i = 0; i < inner; i += 1) {
          const angle = (Math.PI * 2 * i) / inner;
          const speed = 0.55 + Math.random() * 0.45;
          sparks.push({
            x: cx, y: cy, px: cx, py: cy,
            vx: Math.cos(angle) * speed,
            vy: Math.sin(angle) * speed,
            life: 0.85,
            decay: 0.014,
            color: '#ffffff',
            r: 0.9,
            twinkle: true,
          });
        }
      }

      function launchRocket(w, h) {
        const x = w * (0.1 + Math.random() * 0.8);
        const targetY = h * (0.09 + Math.random() * 0.34);
        const pal = palettes[Math.floor(Math.random() * palettes.length)];
        rockets.push({
          x,
          y: h * (0.55 + Math.random() * 0.35),
          px: x,
          py: h * 0.85,
          vx: (Math.random() - 0.5) * 0.45,
          vy: -(4.2 + Math.random() * 2.1),
          targetY,
          pal,
          color: pal[0],
        });
      }

      return ({ w, h, ctx }, dt, now) => {
        if (now >= nextLaunchAt && rockets.length < 3 && sparks.length < 180) {
          launchRocket(w, h);
          nextLaunchAt = now + 1150 + Math.random() * 1650;
        }
        ctx.clearRect(0, 0, w, h);

        // Subtle twinkling night stars
        for (let i = 0; i < stars.length; i += 1) {
          const st = stars[i];
          st.phase += st.speed * dt;
          const a = 0.08 + 0.18 * (0.5 + 0.5 * Math.sin(st.phase));
          ctx.fillStyle = `rgba(255, 250, 235, ${a.toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(st.x % Math.max(1, w), st.y % Math.max(1, h * 0.6), st.r, 0, Math.PI * 2);
          ctx.fill();
        }

        // Rising rockets
        for (let i = rockets.length - 1; i >= 0; i -= 1) {
          const r = rockets[i];
          r.px = r.x;
          r.py = r.y;
          r.x += r.vx * dt;
          r.y += r.vy * dt;
          r.vy += 0.03 * dt;
          ctx.save();
          ctx.globalAlpha = 0.48;
          ctx.strokeStyle = r.color;
          ctx.lineWidth = 1.6;
          ctx.lineCap = 'round';
          ctx.beginPath();
          ctx.moveTo(r.px, r.py);
          ctx.lineTo(r.x, r.y);
          ctx.stroke();
          ctx.restore();
          if (r.y <= r.targetY || r.vy >= -0.4) {
            spawnBurst(r.x, r.y, r.pal);
            rockets.splice(i, 1);
          }
        }

        // Bursts
        for (let i = sparks.length - 1; i >= 0; i -= 1) {
          const s = sparks[i];
          s.px = s.x; s.py = s.y;
          s.x += s.vx * dt;
          s.y += s.vy * dt;
          s.vx *= Math.pow(0.964, dt);
          s.vy = s.vy * Math.pow(0.964, dt) + 0.024 * dt;
          s.life -= s.decay * dt;
          if (s.life <= 0) { sparks.splice(i, 1); continue; }
          const flicker = s.twinkle ? (0.65 + 0.35 * Math.sin(now * 0.025 + i)) : 1;
          const alpha = Math.max(0, Math.min(1, s.life * 0.62 * flicker));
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
      };
    });
  }

  /* 3. Valentine's Day: light floating rose hearts & soft petals */
  function drawHeart(ctx, size) {
    ctx.beginPath();
    ctx.moveTo(0, size * 0.3);
    ctx.bezierCurveTo(-size * 0.5, -size * 0.35, -size, size * 0.25, 0, size);
    ctx.bezierCurveTo(size, size * 0.25, size * 0.5, -size * 0.35, 0, size * 0.3);
    ctx.closePath();
    ctx.fill();
  }

  function startValentinesEngine(reducedMotion) {
    if (reducedMotion) return () => {};
    const colors = ['#fda4af', '#fb7185', '#fbcfe8', '#f472b6'];
    return runCanvasLoop((getDims) => {
      const { w, h } = getDims();
      const count = w < 700 ? 20 : 34;
      const hearts = Array.from({ length: count }, () => {
        const depth = Math.random();
        return {
          x: Math.random() * w,
          y: Math.random() * h,
          size: 3.5 + depth * 5.5,
          vy: -(0.18 + depth * 0.34),
          driftAmp: 0.16 + depth * 0.22,
          driftSpeed: 0.008 + Math.random() * 0.01,
          phase: Math.random() * Math.PI * 2,
          rot: (Math.random() - 0.5) * 0.45,
          alpha: 0.12 + depth * 0.2,
          color: colors[Math.floor(Math.random() * colors.length)],
        };
      });

      return ({ w: cw, h: ch, ctx }, dt) => {
        ctx.clearRect(0, 0, cw, ch);
        for (let i = 0; i < hearts.length; i += 1) {
          const p = hearts[i];
          p.phase += p.driftSpeed * dt;
          p.y += p.vy * dt;
          p.x += Math.sin(p.phase) * p.driftAmp * dt;
          if (p.y < -14) { p.y = ch + 12; p.x = Math.random() * cw; }
          if (p.x < -14) p.x = cw + 10;
          if (p.x > cw + 14) p.x = -10;
          ctx.save();
          ctx.translate(p.x, p.y);
          ctx.rotate(p.rot + Math.sin(p.phase) * 0.12);
          ctx.globalAlpha = p.alpha;
          ctx.fillStyle = p.color;
          drawHeart(ctx, p.size);
          ctx.restore();
        }
      };
    });
  }

  /* 4. St. Patrick's Day: light drifting clovers & warm gold motes */
  function drawClover(ctx, size) {
    for (let k = 0; k < 3; k += 1) {
      ctx.save();
      ctx.rotate((Math.PI * 2 * k) / 3);
      ctx.beginPath();
      ctx.arc(0, -size * 0.45, size * 0.42, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    ctx.beginPath();
    ctx.strokeStyle = ctx.fillStyle;
    ctx.lineWidth = Math.max(0.8, size * 0.16);
    ctx.moveTo(0, 0);
    ctx.quadraticCurveTo(size * 0.15, size * 0.65, size * 0.35, size * 0.95);
    ctx.stroke();
  }

  function startStPatricksEngine(reducedMotion) {
    if (reducedMotion) return () => {};
    const greens = ['#34d399', '#10b981', '#6ee7b7'];
    return runCanvasLoop((getDims) => {
      const { w, h } = getDims();
      const count = w < 700 ? 24 : 40;
      const items = Array.from({ length: count }, (_, idx) => {
        const depth = Math.random();
        const isGold = idx % 3 === 0;
        return {
          isGold,
          x: Math.random() * w,
          y: Math.random() * h,
          size: isGold ? (1.1 + depth * 1.5) : (3.8 + depth * 4.4),
          vy: 0.18 + depth * 0.35,
          driftAmp: 0.16 + depth * 0.25,
          driftSpeed: 0.008 + Math.random() * 0.011,
          phase: Math.random() * Math.PI * 2,
          rot: Math.random() * Math.PI * 2,
          vrot: (Math.random() - 0.5) * 0.008,
          alpha: isGold ? (0.16 + depth * 0.24) : (0.12 + depth * 0.18),
          color: isGold ? '#fde68a' : greens[Math.floor(Math.random() * greens.length)],
        };
      });

      return ({ w: cw, h: ch, ctx }, dt) => {
        ctx.clearRect(0, 0, cw, ch);
        for (let i = 0; i < items.length; i += 1) {
          const p = items[i];
          p.phase += p.driftSpeed * dt;
          p.y += p.vy * dt;
          p.x += Math.sin(p.phase) * p.driftAmp * dt;
          p.rot += p.vrot * dt;
          if (p.y > ch + 14) { p.y = -12; p.x = Math.random() * cw; }
          if (p.x < -14) p.x = cw + 10;
          if (p.x > cw + 14) p.x = -10;
          ctx.save();
          ctx.translate(p.x, p.y);
          ctx.globalAlpha = p.alpha;
          ctx.fillStyle = p.color;
          if (p.isGold) {
            ctx.beginPath();
            ctx.arc(0, 0, p.size, 0, Math.PI * 2);
            ctx.fill();
          } else {
            ctx.rotate(p.rot);
            drawClover(ctx, p.size);
          }
          ctx.restore();
        }
      };
    });
  }

  /* 5. Summer: warm evening fireflies & soft golden bokeh */
  function startSummerEngine(reducedMotion) {
    if (reducedMotion) return () => {};
    const colors = ['#fde68a', '#fed7aa', '#fef3c7', '#7dd3fc'];
    return runCanvasLoop((getDims) => {
      const { w, h } = getDims();
      const count = w < 700 ? 22 : 38;
      const motes = Array.from({ length: count }, () => {
        const depth = Math.random();
        return {
          x: Math.random() * w,
          y: Math.random() * h,
          r: 1.2 + depth * 2.4,
          vx: (Math.random() - 0.5) * 0.22,
          vy: -(0.08 + depth * 0.18),
          phase: Math.random() * Math.PI * 2,
          pulseSpeed: 0.015 + Math.random() * 0.02,
          maxAlpha: 0.14 + depth * 0.24,
          color: colors[Math.floor(Math.random() * colors.length)],
        };
      });

      return ({ w: cw, h: ch, ctx }, dt) => {
        ctx.clearRect(0, 0, cw, ch);
        for (let i = 0; i < motes.length; i += 1) {
          const m = motes[i];
          m.phase += m.pulseSpeed * dt;
          m.x += (m.vx + Math.sin(m.phase * 0.7) * 0.12) * dt;
          m.y += m.vy * dt;
          if (m.y < -12) { m.y = ch + 10; m.x = Math.random() * cw; }
          if (m.x < -12) m.x = cw + 10;
          if (m.x > cw + 12) m.x = -10;
          const glow = 0.35 + 0.65 * (0.5 + 0.5 * Math.sin(m.phase));
          ctx.save();
          ctx.globalAlpha = m.maxAlpha * glow;
          ctx.fillStyle = m.color;
          ctx.shadowColor = m.color;
          ctx.shadowBlur = m.r * 4;
          ctx.beginPath();
          ctx.arc(m.x, m.y, m.r, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
      };
    });
  }

  /* 6. Halloween: soft drifting amber/violet embers + subtle tiny gliding bats */
  function drawBat(ctx, size, flap) {
    const wingY = Math.sin(flap) * size * 0.42;
    ctx.beginPath();
    ctx.moveTo(0, -size * 0.15);
    ctx.quadraticCurveTo(-size * 0.5, -size * 0.55 + wingY, -size, wingY);
    ctx.quadraticCurveTo(-size * 0.55, size * 0.15 + wingY * 0.4, -size * 0.22, size * 0.18);
    ctx.lineTo(0, size * 0.35);
    ctx.lineTo(size * 0.22, size * 0.18);
    ctx.quadraticCurveTo(size * 0.55, size * 0.15 + wingY * 0.4, size, wingY);
    ctx.quadraticCurveTo(size * 0.5, -size * 0.55 + wingY, 0, -size * 0.15);
    ctx.closePath();
    ctx.fill();
  }

  function startHalloweenEngine(reducedMotion) {
    if (reducedMotion) return () => {};
    const emberColors = ['#fb923c', '#f97316', '#c084fc', '#fde68a'];
    return runCanvasLoop((getDims) => {
      const { w, h } = getDims();
      const embers = Array.from({ length: w < 700 ? 22 : 36 }, () => {
        const depth = Math.random();
        return {
          x: Math.random() * w,
          y: Math.random() * h,
          r: 1.0 + depth * 1.7,
          vy: -(0.14 + depth * 0.28),
          phase: Math.random() * Math.PI * 2,
          driftSpeed: 0.01 + Math.random() * 0.012,
          alpha: 0.14 + depth * 0.22,
          color: emberColors[Math.floor(Math.random() * emberColors.length)],
        };
      });

      const bats = Array.from({ length: w < 700 ? 4 : 7 }, () => ({
        x: Math.random() * w,
        y: 30 + Math.random() * Math.max(80, h * 0.55),
        size: 5 + Math.random() * 4.5,
        vx: (Math.random() < 0.5 ? -1 : 1) * (0.35 + Math.random() * 0.45),
        phase: Math.random() * Math.PI * 2,
        flap: Math.random() * Math.PI * 2,
        alpha: 0.18 + Math.random() * 0.14,
      }));

      return ({ w: cw, h: ch, ctx }, dt) => {
        ctx.clearRect(0, 0, cw, ch);
        for (let i = 0; i < embers.length; i += 1) {
          const e = embers[i];
          e.phase += e.driftSpeed * dt;
          e.y += e.vy * dt;
          e.x += Math.sin(e.phase) * 0.2 * dt;
          if (e.y < -8) { e.y = ch + 8; e.x = Math.random() * cw; }
          ctx.beginPath();
          ctx.arc(e.x, e.y, e.r, 0, Math.PI * 2);
          ctx.fillStyle = e.color;
          ctx.globalAlpha = e.alpha;
          ctx.fill();
        }
        ctx.globalAlpha = 1;
        for (let i = 0; i < bats.length; i += 1) {
          const b = bats[i];
          b.phase += 0.018 * dt;
          b.flap += 0.12 * dt;
          b.x += b.vx * dt;
          b.y += Math.sin(b.phase) * 0.18 * dt;
          if (b.vx > 0 && b.x > cw + 24) { b.x = -24; b.y = 30 + Math.random() * Math.max(80, ch * 0.55); }
          if (b.vx < 0 && b.x < -24) { b.x = cw + 24; b.y = 30 + Math.random() * Math.max(80, ch * 0.55); }
          ctx.save();
          ctx.translate(b.x, b.y);
          ctx.globalAlpha = b.alpha;
          ctx.fillStyle = '#c4b5fd';
          drawBat(ctx, b.size, b.flap);
          ctx.restore();
        }
      };
    });
  }

  function startEngineForMode(mode, reducedMotion) {
    switch (mode) {
      case 'christmas':
        return startSnowEngine(reducedMotion);
      case 'newyear':
        return startFireworksEngine(reducedMotion, [
          ['#fde68a', '#fef3c7', '#f59e0b'],
          ['#fda4af', '#ffe4e6', '#fb7185'],
          ['#93c5fd', '#dbeafe', '#60a5fa'],
          ['#ddd6fe', '#f5f3ff', '#a78bfa'],
          ['#a7f3d0', '#ecfdf5', '#34d399'],
        ]);
      case 'july4':
        return startFireworksEngine(reducedMotion, [
          ['#f87171', '#ef4444', '#fca5a5'],
          ['#f8fafc', '#e2e8f0', '#ffffff'],
          ['#60a5fa', '#3b82f6', '#93c5fd'],
          ['#f87171', '#f8fafc', '#60a5fa'],
        ]);
      case 'valentines':
        return startValentinesEngine(reducedMotion);
      case 'stpatricks':
        return startStPatricksEngine(reducedMotion);
      case 'summer':
        return startSummerEngine(reducedMotion);
      case 'halloween':
        return startHalloweenEngine(reducedMotion);
      default:
        return null;
    }
  }

  function init() {
    const mode = detectHolidayMode();
    if (!mode || !THEME_CLASSES[mode]) return;

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    document.body.classList.add(THEME_CLASSES[mode]);
    startEngineForMode(mode, reducedMotion);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
