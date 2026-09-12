/**
 * 落地页鼠标跟随「水流」背景：纯 canvas 2D，零依赖。
 * 粒子沿正弦合成流场漂移，指针（含触摸）作扰动源；低对比、不拦截交互。
 * 可调参数集中在文件顶部常量，改强度时优先动这几项。
 */
import { useEffect, useRef } from 'react';

/** devicePixelRatio 上限：1.5（任务允许 2，取更省的一档） */
const DPR_CAP = 1.5;
/** 指针位置 lerp 系数（越大越跟手） */
const MOUSE_LERP = 0.13;
/** 扰动半径（CSS px）；移动端会再乘 MOBILE_RADIUS_SCALE */
const DISTURB_RADIUS = 190;
const MOBILE_RADIUS_SCALE = 0.74;
/** 靠近指针时的径向推开 / 切向绕流强度 */
const DISTURB_PUSH = 3.0;
const DISTURB_SWIRL = 1.7;
/** 每帧 destination-out 淡出（越小拖尾越长） */
const TRAIL_FADE = 0.035;
/** 浅色 / 深色主题描边 alpha（素雅可见；压文字时收到 0.14 / 0.18） */
const LINE_ALPHA_LIGHT = 0.16;
const LINE_ALPHA_DARK = 0.20;
const LINE_WIDTH = 1.22;
const LINE_WIDTH_MOBILE = 1.1;
/** 流场空间频率 */
const FIELD_SCALE = 0.00112;
/** 视口面积 → 粒子数：桌面 / 移动（含 coarse pointer） */
const DESKTOP_AREA_DIV = 4200;
const DESKTOP_COUNT_MIN = 200;
const DESKTOP_COUNT_MAX = 380;
const MOBILE_AREA_DIV = 8000;
const MOBILE_COUNT_MIN = 90;
const MOBILE_COUNT_MAX = 150;

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n));
}

function prefersReducedMotion() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function isMobileView() {
  return window.matchMedia('(pointer: coarse)').matches || window.innerWidth < 768;
}

function particleBudget(cssW, cssH) {
  const area = cssW * cssH;
  if (isMobileView()) {
    return Math.round(clamp(area / MOBILE_AREA_DIV, MOBILE_COUNT_MIN, MOBILE_COUNT_MAX));
  }
  return Math.round(clamp(area / DESKTOP_AREA_DIV, DESKTOP_COUNT_MIN, DESKTOP_COUNT_MAX));
}

function parseCssColor(value) {
  const raw = String(value || '').trim();
  if (!raw) return { r: 20, g: 20, b: 20 };
  if (raw.charAt(0) === '#') {
    let hex = raw.slice(1);
    if (hex.length === 3) {
      hex = hex.split('').map((ch) => ch + ch).join('');
    }
    const n = parseInt(hex.slice(0, 6), 16);
    if (Number.isFinite(n)) {
      return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
    }
  }
  const m = raw.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i);
  if (m) {
    return { r: Number(m[1]), g: Number(m[2]), b: Number(m[3]) };
  }
  return { r: 20, g: 20, b: 20 };
}

function readThemeInk(el) {
  const styles = getComputedStyle(el || document.documentElement);
  const main = parseCssColor(styles.getPropertyValue('--text-main'));
  const sub = parseCssColor(styles.getPropertyValue('--text-sub'));
  const dark = document.documentElement.getAttribute('data-theme') === 'dark';
  return {
    r: Math.round(main.r * 0.58 + sub.r * 0.42),
    g: Math.round(main.g * 0.58 + sub.g * 0.42),
    b: Math.round(main.b * 0.58 + sub.b * 0.42),
    alpha: dark ? LINE_ALPHA_DARK : LINE_ALPHA_LIGHT,
  };
}

function fieldAngle(x, y, t) {
  const nx = x * FIELD_SCALE;
  const ny = y * FIELD_SCALE;
  return (
    Math.sin(nx * 1.68 + t * 0.00021) * 1.04
    + Math.cos(ny * 1.32 - t * 0.00016) * 0.86
    + Math.sin((nx + ny) * 0.7 + t * 0.00011) * 0.52
  );
}

function spawnParticle(cssW, cssH) {
  return {
    x: Math.random() * cssW,
    y: Math.random() * cssH,
    px: 0,
    py: 0,
    life: 50 + Math.random() * 160,
  };
}

export default function FlowBackground() {
  const wrapRef = useRef(null);
  const canvasRef = useRef(null);

  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return undefined;

    const ctx = canvas.getContext('2d', { alpha: true, desynchronized: true });
    if (!ctx) return undefined;

    let disposed = false;
    let raf = 0;
    let cssW = 0;
    let cssH = 0;
    let particles = [];
    let ink = readThemeInk(wrap);
    let lastT = 0;
    let reduced = prefersReducedMotion();
    const mouse = { x: 0, y: 0, tx: 0, ty: 0, active: false };

    function drawStatic() {
      ctx.setTransform(Math.min(window.devicePixelRatio || 1, DPR_CAP), 0, 0, Math.min(window.devicePixelRatio || 1, DPR_CAP), 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);
      ctx.strokeStyle = `rgba(${ink.r},${ink.g},${ink.b},${ink.alpha * 0.88})`;
      ctx.lineWidth = isMobileView() ? LINE_WIDTH_MOBILE : LINE_WIDTH;
      ctx.lineCap = 'round';
      const step = 56;
      for (let y = 20; y < cssH; y += step) {
        ctx.beginPath();
        for (let x = 0; x <= cssW; x += 12) {
          const yy = y + Math.sin(fieldAngle(x, y, 0)) * 5;
          if (x === 0) ctx.moveTo(x, yy);
          else ctx.lineTo(x, yy);
        }
        ctx.stroke();
      }
    }

    function resize() {
      const rect = wrap.getBoundingClientRect();
      const nextW = Math.max(1, Math.round(rect.width));
      const nextH = Math.max(1, Math.round(rect.height));
      const dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP);
      cssW = nextW;
      cssH = nextH;
      canvas.width = Math.round(nextW * dpr);
      canvas.height = Math.round(nextH * dpr);
      canvas.style.width = `${nextW}px`;
      canvas.style.height = `${nextH}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ink = readThemeInk(wrap);
      const n = particleBudget(nextW, nextH);
      particles = Array.from({ length: n }, () => spawnParticle(nextW, nextH));
      for (let i = 0; i < particles.length; i += 1) {
        particles[i].px = particles[i].x;
        particles[i].py = particles[i].y;
      }
      if (reduced) drawStatic();
    }

    function tick(t) {
      if (disposed || document.hidden || reduced) {
        raf = 0;
        return;
      }
      const dt = lastT ? Math.min(32, t - lastT) : 16;
      lastT = t;
      const scale = dt / 16;

      mouse.x += (mouse.tx - mouse.x) * MOUSE_LERP;
      mouse.y += (mouse.ty - mouse.y) * MOUSE_LERP;

      ctx.globalCompositeOperation = 'destination-out';
      ctx.fillStyle = `rgba(0,0,0,${TRAIL_FADE})`;
      ctx.fillRect(0, 0, cssW, cssH);
      ctx.globalCompositeOperation = 'source-over';

      ctx.strokeStyle = `rgba(${ink.r},${ink.g},${ink.b},${ink.alpha})`;
      ctx.lineWidth = isMobileView() ? LINE_WIDTH_MOBILE : LINE_WIDTH;
      ctx.lineCap = 'round';
      ctx.beginPath();

      const radius = DISTURB_RADIUS * (isMobileView() ? MOBILE_RADIUS_SCALE : 1);
      const r2 = radius * radius;
      const pad = 10;

      for (let i = 0; i < particles.length; i += 1) {
        const p = particles[i];
        p.px = p.x;
        p.py = p.y;

        const ang = fieldAngle(p.x, p.y, t);
        const speed = 0.58 + 0.2 * Math.sin(p.x * 0.0018 + t * 0.00028);
        let vx = Math.cos(ang) * speed * scale;
        let vy = Math.sin(ang) * speed * scale;

        if (mouse.active) {
          const dx = p.x - mouse.x;
          const dy = p.y - mouse.y;
          const d2 = dx * dx + dy * dy;
          if (d2 < r2 && d2 > 0.25) {
            const d = Math.sqrt(d2);
            const f = 1 - d / radius;
            const nx = dx / d;
            const ny = dy / d;
            vx += (nx * DISTURB_PUSH + -ny * DISTURB_SWIRL) * f;
            vy += (ny * DISTURB_PUSH + nx * DISTURB_SWIRL) * f;
          }
        }

        p.x += vx;
        p.y += vy;
        p.life -= 1;

        if (
          p.x < -pad
          || p.x > cssW + pad
          || p.y < -pad
          || p.y > cssH + pad
          || p.life < 0
        ) {
          const next = spawnParticle(cssW, cssH);
          p.x = next.x;
          p.y = next.y;
          p.px = next.x;
          p.py = next.y;
          p.life = next.life;
          continue;
        }

        ctx.moveTo(p.px, p.py);
        ctx.lineTo(p.x, p.y);
      }

      ctx.stroke();
      raf = requestAnimationFrame(tick);
    }

    function startLoop() {
      if (disposed || reduced || document.hidden || raf) return;
      lastT = 0;
      raf = requestAnimationFrame(tick);
    }

    function stopLoop() {
      if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    }

    function onPointer(event) {
      const src = event.touches && event.touches[0] ? event.touches[0] : event;
      if (!src || typeof src.clientX !== 'number') return;
      const rect = wrap.getBoundingClientRect();
      mouse.tx = src.clientX - rect.left;
      mouse.ty = src.clientY - rect.top;
      if (!mouse.active) {
        mouse.x = mouse.tx;
        mouse.y = mouse.ty;
      }
      mouse.active = true;
    }

    function onPointerLeave(event) {
      if (event.relatedTarget) return;
      mouse.active = false;
    }

    function onVisibility() {
      if (disposed || reduced) return;
      if (document.hidden) {
        stopLoop();
        return;
      }
      startLoop();
    }

    function onTheme() {
      ink = readThemeInk(wrap);
    }

    function onMotionChange() {
      reduced = prefersReducedMotion();
      if (reduced) {
        stopLoop();
        drawStatic();
        return;
      }
      startLoop();
    }

    resize();

    const ro = new ResizeObserver(() => {
      if (disposed) return;
      resize();
    });
    ro.observe(wrap);

    const themeObs = new MutationObserver(onTheme);
    themeObs.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'class', 'style'],
    });

    const motionMq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const schemeMq = window.matchMedia('(prefers-color-scheme: dark)');
    const listenMq = (mq, fn) => {
      if (mq.addEventListener) mq.addEventListener('change', fn);
      else mq.addListener(fn);
    };
    const unlistenMq = (mq, fn) => {
      if (mq.removeEventListener) mq.removeEventListener('change', fn);
      else mq.removeListener(fn);
    };
    listenMq(motionMq, onMotionChange);
    listenMq(schemeMq, onTheme);

    window.addEventListener('pointermove', onPointer, { passive: true });
    window.addEventListener('touchmove', onPointer, { passive: true });
    document.addEventListener('mouseleave', onPointerLeave);
    document.addEventListener('visibilitychange', onVisibility);

    if (!reduced) startLoop();

    return () => {
      disposed = true;
      stopLoop();
      ro.disconnect();
      themeObs.disconnect();
      unlistenMq(motionMq, onMotionChange);
      unlistenMq(schemeMq, onTheme);
      window.removeEventListener('pointermove', onPointer);
      window.removeEventListener('touchmove', onPointer);
      document.removeEventListener('mouseleave', onPointerLeave);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, []);

  return (
    <div className="landing-flow-bg" ref={wrapRef} aria-hidden="true">
      <canvas ref={canvasRef} />
    </div>
  );
}
