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

  function mountChristmasTitleLights() {
    const titleEl = document.querySelector('.site-title');
    if (!titleEl || titleEl.querySelector('.title-xmas-lights')) return;
    titleEl.classList.add('has-xmas-lights');

    // Generate dense miniature pine needles along the curved garland path
    const needleSegments = [];
    for (let x = 6; x <= 254; x += 7) {
      const t = x / 260;
      const baseY = 12 + Math.sin(t * Math.PI * 4) * 3.2;
      const tilt = (x % 14 === 0 ? -1 : 1);
      needleSegments.push(
        `<line class="xmas-needle n1" x1="${x}" y1="${baseY.toFixed(1)}" x2="${(x - 4.5).toFixed(1)}" y2="${(baseY - 4.2 * tilt).toFixed(1)}" />`,
        `<line class="xmas-needle n2" x1="${x}" y1="${baseY.toFixed(1)}" x2="${(x + 4.2).toFixed(1)}" y2="${(baseY + 3.8 * tilt).toFixed(1)}" />`
      );
    }

    // Holly berry clusters nestled into the garland peaks
    const hollyClusters = [
      { x: 64, y: 12.5 },
      { x: 196, y: 12.5 },
    ]
      .map(
        (h) =>
          `<g class="xmas-holly">` +
          `<ellipse class="xmas-leaf" cx="${h.x - 5.2}" cy="${h.y - 1.2}" rx="4.5" ry="2.1" transform="rotate(-24 ${h.x - 5.2} ${h.y - 1.2})" />` +
          `<ellipse class="xmas-leaf" cx="${h.x + 5.2}" cy="${h.y - 1.2}" rx="4.5" ry="2.1" transform="rotate(24 ${h.x + 5.2} ${h.y - 1.2})" />` +
          `<circle class="xmas-berry" cx="${h.x}" cy="${h.y - 1.6}" r="1.8" />` +
          `<circle class="xmas-berry" cx="${h.x - 2.1}" cy="${h.y + 0.9}" r="1.7" />` +
          `<circle class="xmas-berry" cx="${h.x + 2.1}" cy="${h.y + 0.9}" r="1.7" />` +
          `<circle class="xmas-berry-shine" cx="${h.x - 0.5}" cy="${h.y - 2.2}" r="0.55" />` +
          '</g>'
      )
      .join('');

    // Glowing glass bulbs with sockets, white-hot filaments & pulsing bokeh halos
    const bulbs = [
      { x: 12,  y: 14.5, c: 'gold',  g: 'a', d: '0s' },
      { x: 38,  y: 11.5, c: 'red',   g: 'b', d: '0.35s' },
      { x: 88,  y: 11.0, c: 'blue',  g: 'a', d: '0.7s' },
      { x: 116, y: 15.0, c: 'amber', g: 'b', d: '1.05s' },
      { x: 144, y: 11.0, c: 'red',   g: 'a', d: '0.2s' },
      { x: 170, y: 14.8, c: 'gold',  g: 'b', d: '0.55s' },
      { x: 222, y: 14.6, c: 'green', g: 'a', d: '0.9s' },
      { x: 248, y: 12.2, c: 'pink',  g: 'b', d: '1.25s' },
    ];

    const bulbMarkup = bulbs
      .map(
        (b) =>
          `<g class="xmas-bulb xmas-c-${b.c} xmas-g-${b.g}" style="--twinkle-delay:${b.d}">` +
          `<circle class="xmas-halo" cx="${b.x}" cy="${b.y + 4.5}" r="11.5" />` +
          `<rect class="xmas-cap" x="${b.x - 1.7}" y="${b.y - 1.4}" width="3.4" height="2.7" rx="0.8" />` +
          `<ellipse class="xmas-glass" cx="${b.x}" cy="${b.y + 4.5}" rx="3.2" ry="4.7" />` +
          `<ellipse class="xmas-core" cx="${b.x - 0.6}" cy="${b.y + 3.5}" rx="1.15" ry="1.9" />` +
          '</g>'
      )
      .join('');

    const wrap = document.createElement('span');
    wrap.className = 'title-xmas-lights';
    wrap.setAttribute('aria-hidden', 'true');
    wrap.innerHTML =
      '<svg viewBox="0 0 260 32" preserveAspectRatio="none" focusable="false">' +
      '<path class="xmas-garland-back" d="M0 14 Q 32 5, 65 13 T 130 12 T 195 13 T 260 13" fill="none" />' +
      `<g class="xmas-needles">${needleSegments.join('')}</g>` +
      '<path class="xmas-wire" d="M0 14 Q 32 5, 65 13 T 130 12 T 195 13 T 260 13" fill="none" />' +
      hollyClusters +
      bulbMarkup +
      '</svg>';
    titleEl.appendChild(wrap);

    // Subtle twinkling golden stars around the title
    const sparkles = document.createElement('span');
    sparkles.className = 'title-xmas-sparkles';
    sparkles.setAttribute('aria-hidden', 'true');
    sparkles.innerHTML =
      '<i class="xmas-star s1"></i><i class="xmas-star s2"></i><i class="xmas-star s3"></i><i class="xmas-star s4"></i>';
    titleEl.appendChild(sparkles);
  }

  function mountHolidayTitleOrnament(mode) {
    const titleEl = document.querySelector('.site-title');
    if (!titleEl || titleEl.querySelector('.title-holiday-art')) return;

    let svgBody = '';
    if (mode === 'newyear') {
      // Art Deco champagne gold starburst arch + twinkling diamond stars
      svgBody =
        '<path d="M6 17 Q 130 2, 254 17" fill="none" stroke="rgba(253,230,138,0.45)" stroke-width="1.2" />' +
        '<path d="M24 19 Q 130 7, 236 19" fill="none" stroke="rgba(196,181,253,0.3)" stroke-width="0.9" stroke-dasharray="3 4" />' +
        '<g class="h-twinkle" style="--d:0s" fill="#fde68a">' +
        '  <polygon points="130,1 132.4,7.4 139,9.5 132.4,11.6 130,18 127.6,11.6 121,9.5 127.6,7.4" />' +
        '</g>' +
        '<circle class="h-pulse" style="--d:0.2s" cx="130" cy="9.5" r="9" fill="rgba(253,230,138,0.28)" />' +
        '<polygon class="h-twinkle" style="--d:0.5s" fill="#fffbeb" points="52,9 53.6,12.8 57.5,14 53.6,15.2 52,19 50.4,15.2 46.5,14 50.4,12.8" />' +
        '<polygon class="h-twinkle" style="--d:1.1s" fill="#c4b5fd" points="208,9 209.6,12.8 213.5,14 209.6,15.2 208,19 206.4,15.2 202.5,14 206.4,12.8" />' +
        '<circle class="h-twinkle" style="--d:0.8s" cx="92" cy="10" r="1.7" fill="#fde68a" />' +
        '<circle class="h-twinkle" style="--d:1.4s" cx="168" cy="10" r="1.7" fill="#fde68a" />' +
        '<circle class="h-twinkle" style="--d:0.3s" cx="18" cy="16" r="1.4" fill="#c4b5fd" />' +
        '<circle class="h-twinkle" style="--d:1.6s" cx="242" cy="16" r="1.4" fill="#c4b5fd" />';
    } else if (mode === 'valentines') {
      // Intertwined velvet rose vine + glowing ruby & blush hearts
      svgBody =
        '<path d="M6 16 Q 68 6, 130 13 T 254 16" fill="none" stroke="rgba(244,114,182,0.45)" stroke-width="1.3" />' +
        '<ellipse cx="44" cy="11" rx="4.5" ry="2" fill="#be185d" opacity="0.65" transform="rotate(-18 44 11)" />' +
        '<ellipse cx="216" cy="11" rx="4.5" ry="2" fill="#be185d" opacity="0.65" transform="rotate(18 216 11)" />' +
        '<g class="h-pulse" style="--d:0s">' +
        '  <path d="M130 16 C122 10 123 4 127.5 5.5 C129 6 130 7.6 130 7.6 C130 7.6 131 6 132.5 5.5 C137 4 138 10 130 16 Z" fill="#fb7185" />' +
        '</g>' +
        '<path class="h-twinkle" style="--d:0.5s" d="M72 14 C67 10 68 6 70.5 7 C71.5 7.4 72 8.4 72 8.4 C72 8.4 72.5 7.4 73.5 7 C76 6 77 10 72 14 Z" fill="#fda4af" />' +
        '<path class="h-twinkle" style="--d:1.1s" d="M188 14 C183 10 184 6 186.5 7 C187.5 7.4 188 8.4 188 8.4 C188 8.4 188.5 7.4 189.5 7 C192 6 193 10 188 14 Z" fill="#f472b6" />' +
        '<circle class="h-twinkle" style="--d:0.8s" cx="22" cy="15" r="1.6" fill="#fbcfe8" />' +
        '<circle class="h-twinkle" style="--d:1.4s" cx="238" cy="15" r="1.6" fill="#fbcfe8" />';
    } else if (mode === 'stpatricks') {
      // Celtic gold filigree arc + emerald shamrock clusters
      const shamrock = (cx, cy, s, delay) =>
        `<g class="h-twinkle" style="--d:${delay}" transform="translate(${cx} ${cy}) scale(${s})">` +
        '<circle cx="0" cy="-3.2" r="2.8" fill="#10b981" />' +
        '<circle cx="-2.9" cy="1.2" r="2.8" fill="#34d399" />' +
        '<circle cx="2.9" cy="1.2" r="2.8" fill="#10b981" />' +
        '<path d="M0 1.5 Q 1 5.5 3 6.8" fill="none" stroke="#34d399" stroke-width="1.2" stroke-linecap="round" />' +
        '</g>';
      svgBody =
        '<path d="M6 16 Q 68 6, 130 12 T 254 16" fill="none" stroke="rgba(251,191,36,0.52)" stroke-width="1.35" />' +
        '<path d="M14 17 Q 72 10, 130 14 T 246 17" fill="none" stroke="rgba(52,211,153,0.42)" stroke-width="1" />' +
        shamrock(130, 10, 1.05, '0s') +
        shamrock(60, 11, 0.82, '0.6s') +
        shamrock(200, 11, 0.82, '1.2s') +
        '<circle class="h-pulse" style="--d:0.3s" cx="95" cy="11" r="2.1" fill="#fbbf24" />' +
        '<circle class="h-pulse" style="--d:0.9s" cx="165" cy="11" r="2.1" fill="#fbbf24" />' +
        '<circle class="h-twinkle" style="--d:1.4s" cx="24" cy="15" r="1.6" fill="#fde68a" />' +
        '<circle class="h-twinkle" style="--d:0.5s" cx="236" cy="15" r="1.6" fill="#fde68a" />';
    } else if (mode === 'summer') {
      // Golden-hour retro sunset crown + ocean wave shimmer
      svgBody =
        '<defs><linearGradient id="sumSun" x1="0" y1="0" x2="0" y2="1">' +
        '<stop offset="0%" stop-color="#fde68a"/><stop offset="55%" stop-color="#fb923c"/><stop offset="100%" stop-color="#f43f5e"/>' +
        '</linearGradient></defs>' +
        '<path d="M114 15 A 16 14 0 0 1 146 15 Z" fill="url(#sumSun)" opacity="0.88" />' +
        '<line x1="115" y1="12" x2="145" y2="12" stroke="#101824" stroke-width="1.1" opacity="0.6" />' +
        '<line x1="118" y1="9" x2="142" y2="9" stroke="#101824" stroke-width="0.9" opacity="0.5" />' +
        '<g class="h-pulse" style="--d:0s" stroke="#fde68a" stroke-width="1.2" stroke-linecap="round">' +
        '  <line x1="130" y1="0" x2="130" y2="3" />' +
        '  <line x1="108" y1="5" x2="112" y2="7.5" />' +
        '  <line x1="152" y1="5" x2="148" y2="7.5" />' +
        '</g>' +
        '<path d="M6 17 Q 45 13, 84 16 T 162 16 T 254 17" fill="none" stroke="rgba(56,189,248,0.55)" stroke-width="1.35" />' +
        '<circle class="h-twinkle" style="--d:0.4s" cx="46" cy="12" r="1.6" fill="#fde68a" />' +
        '<circle class="h-twinkle" style="--d:1.1s" cx="214" cy="12" r="1.6" fill="#7dd3fc" />';
    } else if (mode === 'july4') {
      // Patriotic bunting swoops + crisp crimson/white/blue stars
      const star = (cx, cy, fill, delay) =>
        `<polygon class="h-twinkle" style="--d:${delay}" fill="${fill}" points="${cx},${cy - 4.5} ${cx + 1.3},${cy - 1.3} ${cx + 4.5},${cy - 1} ${cx + 2},${cy + 1.2} ${cx + 2.8},${cy + 4.4} ${cx},${cy + 2.6} ${cx - 2.8},${cy + 4.4} ${cx - 2},${cy + 1.2} ${cx - 4.5},${cy - 1} ${cx - 1.3},${cy - 1.3}" />`;
      svgBody =
        '<path d="M6 14 Q 68 20, 130 12 Q 192 20, 254 14" fill="none" stroke="rgba(248,113,113,0.62)" stroke-width="1.5" />' +
        '<path d="M6 16 Q 68 22, 130 14 Q 192 22, 254 16" fill="none" stroke="rgba(96,165,250,0.65)" stroke-width="1.3" />' +
        star(130, 10, '#ffffff', '0s') +
        star(64, 15, '#f87171', '0.5s') +
        star(196, 15, '#60a5fa', '1.0s') +
        star(22, 13, '#60a5fa', '0.8s') +
        star(238, 13, '#f87171', '1.3s');
    } else if (mode === 'halloween') {
      // Gnarled haunted branch + harvest crescent moon + little spider on thread
      svgBody =
        '<path d="M6 15 Q 52 9, 98 13 Q 156 17, 212 10 Q 234 8, 254 14" fill="none" stroke="rgba(192,132,252,0.45)" stroke-width="1.5" stroke-linecap="round" />' +
        '<path d="M72 11 L 64 5 M 184 12 L 194 5" fill="none" stroke="rgba(192,132,252,0.4)" stroke-width="1.1" stroke-linecap="round" />' +
        '<g class="h-pulse" style="--d:0s">' +
        '  <path d="M133 3 A 6.5 6.5 0 1 0 133 15 A 4.8 4.8 0 1 1 133 3 Z" fill="#fb923c" />' +
        '</g>' +
        '<line x1="216" y1="10" x2="216" y2="22" stroke="rgba(226,232,240,0.42)" stroke-width="0.7" />' +
        '<g transform="translate(216 23)">' +
        '  <circle cx="0" cy="0" r="2.2" fill="#e9d5ff" />' +
        '  <path d="M-4 -1 L 4 1 M -4 1 L 4 -1 M -3.5 -2.2 L 3.5 2.2" stroke="#e9d5ff" stroke-width="0.75" />' +
        '</g>' +
        '<circle class="h-twinkle" style="--d:0.6s" cx="44" cy="11" r="1.7" fill="#fb923c" />' +
        '<circle class="h-twinkle" style="--d:1.2s" cx="168" cy="13" r="1.5" fill="#c084fc" />';
    }

    if (!svgBody) return;
    titleEl.classList.add('has-holiday-ornament');
    const wrap = document.createElement('span');
    wrap.className = 'title-holiday-art';
    wrap.setAttribute('aria-hidden', 'true');
    wrap.innerHTML = `<svg viewBox="0 0 260 28" preserveAspectRatio="none" focusable="false">${svgBody}</svg>`;
    titleEl.appendChild(wrap);
  }

  function init() {
    const mode = detectHolidayMode();
    if (!mode || !THEME_CLASSES[mode]) return;

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    document.body.classList.add(THEME_CLASSES[mode]);
    if (mode === 'christmas') {
      mountChristmasTitleLights();
    } else {
      mountHolidayTitleOrnament(mode);
    }
    startEngineForMode(mode, reducedMotion);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
