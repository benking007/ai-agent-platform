/**
 * 落地页「游荡钱币」背景：纯 canvas 2D，零依赖。
 * 金币分三层缓慢漂移，指针（含触摸）作径向斥力并短暂加快翻面；低对比、不拦截交互。
 * 可调参数集中在文件顶部常量。暖金一键关闭：把 GOLD_TINT 设为 false（或 GOLD_TINT_MIX = 0）。
 */
import { useEffect, useRef } from 'react';

/** devicePixelRatio 上限 */
const DPR_CAP = 1.5;
/** 指针位置 lerp 系数（越大越跟手） */
const MOUSE_LERP = 0.13;

/** 斥力半径（CSS px）；移动端再乘 MOBILE_RADIUS_SCALE */
const REPEL_RADIUS = 160;
const MOBILE_RADIUS_SCALE = 0.74;
/** 径向推开强度（每 16ms 帧，带距离衰减） */
const REPEL_STRENGTH = 2.4;

/** 游荡速度（CSS px / 16ms）；上下浮动幅度 */
const DRIFT_SPEED = 0.22;
const BOB_AMP = 0.18;
/** 基础自转（rad / ms）与被推开时的额外自转、衰减 */
const SPIN_SPEED = 0.00055;
const SPIN_BOOST = 0.0042;
const SPIN_DECAY = 0.94;
/** 翻面横向缩放下限，避免完全侧立看不见 */
const FLIP_MIN = 0.14;

/** 浅色 / 深色主题描边 alpha；填充接近描边，衬出 ¥ 挖孔透底 */
const LINE_ALPHA_LIGHT = 0.14;
const LINE_ALPHA_DARK = 0.18;
const FILL_ALPHA_RATIO = 0.92;
const LINE_WIDTH = 1.15;
const LINE_WIDTH_MOBILE = 1.05;
/** ¥ 挖孔线宽相对原笔画的倍率（略粗，保证孔清晰） */
const HOLE_STROKE_SCALE = 2.1;
/** reduced-motion 静态帧可见度倍率（不要几乎看不见） */
const STATIC_ALPHA_SCALE = 1.2;

/** 暖金开关：false 或 GOLD_TINT_MIX = 0 即纯墨色线稿 */
const GOLD_TINT = true;
const GOLD_TINT_MIX = 0.32;
/** hsl(42, 55%, 55%) */
const GOLD_RGB = { r: 203, g: 165, b: 77 };

/** 视口面积 → 金币数：桌面约 40–80、移动约 20–40 */
const DESKTOP_AREA_DIV = 22000;
const DESKTOP_COUNT_MIN = 40;
const DESKTOP_COUNT_MAX = 80;
const MOBILE_AREA_DIV = 16000;
const MOBILE_COUNT_MIN = 20;
const MOBILE_COUNT_MAX = 40;

/** 三层深度：远小淡慢 → 近大实快（radius 为 CSS px） */
const LAYERS = [
  { radius: 9.5, alpha: 0.52, speed: 0.52, spin: 0.62 },
  { radius: 13, alpha: 0.78, speed: 0.78, spin: 0.88 },
  { radius: 16.5, alpha: 1, speed: 1, spin: 1.12 },
];

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n));
}

function prefersReducedMotion() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

function isMobileView() {
  return window.matchMedia('(pointer: coarse)').matches || window.innerWidth < 768;
}

function coinBudget(cssW, cssH) {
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
  let r = Math.round(main.r * 0.58 + sub.r * 0.42);
  let g = Math.round(main.g * 0.58 + sub.g * 0.42);
  let b = Math.round(main.b * 0.58 + sub.b * 0.42);
  if (GOLD_TINT && GOLD_TINT_MIX > 0) {
    const mix = clamp(GOLD_TINT_MIX, 0, 1);
    r = Math.round(r * (1 - mix) + GOLD_RGB.r * mix);
    g = Math.round(g * (1 - mix) + GOLD_RGB.g * mix);
    b = Math.round(b * (1 - mix) + GOLD_RGB.b * mix);
  }
  return {
    r,
    g,
    b,
    alpha: dark ? LINE_ALPHA_DARK : LINE_ALPHA_LIGHT,
  };
}

function spawnCoin(cssW, cssH, layer) {
  const spec = LAYERS[layer];
  return {
    x: Math.random() * cssW,
    y: Math.random() * cssH,
    layer,
    radius: spec.radius * (0.9 + Math.random() * 0.2),
    alpha: spec.alpha,
    speed: spec.speed,
    spin: spec.spin * SPIN_SPEED * (0.75 + Math.random() * 0.5),
    angle: Math.random() * Math.PI * 2,
    spinBoost: 0,
    wx: 0.0001 + Math.random() * 0.0001,
    wy: 0.00008 + Math.random() * 0.0001,
    wx2: 0.00018 + Math.random() * 0.00012,
    px: Math.random() * Math.PI * 2,
    py: Math.random() * Math.PI * 2,
    px2: Math.random() * Math.PI * 2,
    bobW: 0.0006 + Math.random() * 0.0005,
    bobP: Math.random() * Math.PI * 2,
    ampX: DRIFT_SPEED * spec.speed * (0.75 + Math.random() * 0.5),
    ampY: DRIFT_SPEED * spec.speed * 0.62 * (0.75 + Math.random() * 0.5),
  };
}

function spawnAll(cssW, cssH, n) {
  const coins = [];
  for (let i = 0; i < n; i += 1) {
    const layer = i < n * 0.38 ? 0 : i < n * 0.72 ? 1 : 2;
    coins.push(spawnCoin(cssW, cssH, layer));
  }
  return coins;
}

function wrapCoin(coin, cssW, cssH) {
  const pad = coin.radius + 4;
  if (coin.x < -pad) coin.x = cssW + pad;
  else if (coin.x > cssW + pad) coin.x = -pad;
  if (coin.y < -pad) coin.y = cssH + pad;
  else if (coin.y > cssH + pad) coin.y = -pad;
}

/** 矢量「¥」：两斜笔 + 竖干 + 两横，不依赖字体 */
function strokeYen(ctx, r) {
  const s = r * 0.42;
  ctx.beginPath();
  ctx.moveTo(-s * 0.72, -s * 0.78);
  ctx.lineTo(0, s * 0.08);
  ctx.moveTo(s * 0.72, -s * 0.78);
  ctx.lineTo(0, s * 0.08);
  ctx.moveTo(0, s * 0.08);
  ctx.lineTo(0, s * 0.82);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(-s * 0.42, s * 0.02);
  ctx.lineTo(s * 0.42, s * 0.02);
  ctx.moveTo(-s * 0.36, s * 0.28);
  ctx.lineTo(s * 0.36, s * 0.28);
  ctx.stroke();
}

function drawCoin(ctx, coin, ink, lineW, alphaScale) {
  const flip = Math.cos(coin.angle);
  const sx = Math.max(FLIP_MIN, Math.abs(flip));
  const r = coin.radius;
  const a = ink.alpha * coin.alpha * alphaScale;
  const strokeW = lineW / sx;

  ctx.save();
  ctx.translate(coin.x, coin.y);
  ctx.scale(sx, 1);
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.lineWidth = strokeW;

  ctx.beginPath();
  ctx.arc(0, 0, r, 0, Math.PI * 2);
  ctx.fillStyle = `rgba(${ink.r},${ink.g},${ink.b},${a * FILL_ALPHA_RATIO})`;
  ctx.fill();

  if (flip >= 0) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(0, 0, r, 0, Math.PI * 2);
    ctx.clip();
    ctx.lineWidth = strokeW * HOLE_STROKE_SCALE;
    ctx.strokeStyle = 'rgba(0,0,0,1)';
    ctx.globalCompositeOperation = 'destination-out';
    strokeYen(ctx, r);
    ctx.globalCompositeOperation = 'source-over';
    ctx.restore();
  }

  ctx.lineWidth = strokeW;
  ctx.strokeStyle = `rgba(${ink.r},${ink.g},${ink.b},${a})`;
  ctx.beginPath();
  ctx.arc(0, 0, r, 0, Math.PI * 2);
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(0, 0, r * 0.76, 0, Math.PI * 2);
  ctx.stroke();

  const tickIn = r * 0.8;
  const tickOut = r * 0.93;
  ctx.beginPath();
  ctx.moveTo(0, -tickOut);
  ctx.lineTo(0, -tickIn);
  ctx.moveTo(0, tickIn);
  ctx.lineTo(0, tickOut);
  ctx.stroke();

  if (flip < 0) {
    ctx.beginPath();
    ctx.moveTo(-r * 0.16, 0);
    ctx.lineTo(r * 0.16, 0);
    ctx.stroke();
  }

  ctx.restore();
}

export default function CoinBackground() {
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
    let coins = [];
    let ink = readThemeInk(wrap);
    let lastT = 0;
    let reduced = prefersReducedMotion();
    const mouse = { x: 0, y: 0, tx: 0, ty: 0, active: false };

    function paintFrame(alphaScale) {
      const dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);
      const lineW = isMobileView() ? LINE_WIDTH_MOBILE : LINE_WIDTH;
      for (let i = 0; i < coins.length; i += 1) {
        drawCoin(ctx, coins[i], ink, lineW, alphaScale);
      }
    }

    function drawStatic() {
      paintFrame(STATIC_ALPHA_SCALE);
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
      coins = spawnAll(nextW, nextH, coinBudget(nextW, nextH));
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

      const radius = REPEL_RADIUS * (isMobileView() ? MOBILE_RADIUS_SCALE : 1);
      const r2 = radius * radius;

      for (let i = 0; i < coins.length; i += 1) {
        const c = coins[i];
        let vx = (Math.sin(t * c.wx + c.px) + Math.sin(t * c.wx2 + c.px2) * 0.45) * c.ampX * scale;
        let vy = (Math.cos(t * c.wy + c.py) * c.ampY + Math.sin(t * c.bobW + c.bobP) * BOB_AMP * c.speed) * scale;

        if (mouse.active) {
          const dx = c.x - mouse.x;
          const dy = c.y - mouse.y;
          const d2 = dx * dx + dy * dy;
          if (d2 < r2 && d2 > 0.25) {
            const d = Math.sqrt(d2);
            const falloff = (1 - d / radius) ** 2;
            vx += (dx / d) * REPEL_STRENGTH * falloff * scale;
            vy += (dy / d) * REPEL_STRENGTH * falloff * scale;
            c.spinBoost = Math.max(c.spinBoost, SPIN_BOOST * (1 - d / radius));
          }
        }

        c.x += vx;
        c.y += vy;
        c.angle += (c.spin + c.spinBoost) * dt;
        c.spinBoost *= SPIN_DECAY;
        wrapCoin(c, cssW, cssH);
      }

      paintFrame(1);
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
      if (reduced) drawStatic();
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
    <div className="landing-coin-bg" ref={wrapRef} aria-hidden="true">
      <canvas ref={canvasRef} />
    </div>
  );
}
