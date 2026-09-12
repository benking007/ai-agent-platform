/**
 * 落地页「游荡方孔圆钱」背景：纯 canvas 2D，零依赖。
 * 三层古钱缓慢漂移，指针（含触摸）作径向斥力并短暂加快翻面；低对比、不拦截交互。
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

/** 墨色线稿描边 alpha（仅 GOLD_TINT 关闭时使用） */
const LINE_ALPHA_LIGHT = 0.22;
const LINE_ALPHA_DARK = 0.28;
const LINE_WIDTH = 1.15;
const LINE_WIDTH_MOBILE = 1.05;
/** reduced-motion 静态帧可见度倍率（不要几乎看不见） */
const STATIC_ALPHA_SCALE = 1.2;

/**
 * 暖金开关：false 或 GOLD_TINT_MIX = 0 即纯墨色线稿。
 * MIX > 0 时走金色三阶（不再把主题墨色按比例混进去，素雅靠总透明度）。
 */
const GOLD_TINT = true;
const GOLD_TINT_MIX = 0.32;
/** 亮金高光 / 主金 / 深金阴影 */
const GOLD_HIGHLIGHT = { r: 232, g: 201, b: 112 };
const GOLD_MID = { r: 203, g: 165, b: 77 };
const GOLD_SHADOW = { r: 138, g: 96, b: 38 };
/** 金色古钱总透明度：浅色 / 深色 */
const COIN_ALPHA_LIGHT = 0.36;
const COIN_ALPHA_DARK = 0.44;

/** 孔周四字：上下右左 = 八方來財（字正立，不随 Z 轴转） */
const CASH_CHARS = { top: '八', bottom: '方', right: '來', left: '財' };
const CHAR_FONT_STACK = "'Songti SC','STSong','SimSun','Noto Serif CJK SC','Noto Serif SC',serif";
/** 字号 = 币径 × 该系数 */
const CHAR_SIZE_RATIO = 0.22;
/** 小于该基准半径（CSS px）的币不画字 */
const CHARS_MIN_RADIUS = 15;
/** 四字中心到币心的距离 / 半径 */
const CHAR_ORBIT_RATIO = 0.54;

/** 方孔半宽 / 半径（孔径 = 币径 1/5） */
const HOLE_HALF_RATIO = 0.2;
/** 外缘内圈（双层币缘的内侧） */
const INNER_RIM_RATIO = 0.91;
/** 方孔外框相对孔径的外扩 */
const HOLE_FRAME_PAD = 0.038;

/** 视口面积 → 古钱数：桌面约 12–26、移动约 6–14 */
const DESKTOP_AREA_DIV = 90000;
const DESKTOP_COUNT_MIN = 12;
const DESKTOP_COUNT_MAX = 26;
const MOBILE_AREA_DIV = 36000;
const MOBILE_COUNT_MIN = 6;
const MOBILE_COUNT_MAX = 14;

/** 三层深度：远小淡慢 → 近大实快（radius 为 CSS px） */
const LAYERS = [
  { radius: 16, alpha: 0.52, speed: 0.52, spin: 0.62 },
  { radius: 24, alpha: 0.78, speed: 0.78, spin: 0.88 },
  { radius: 34, alpha: 1, speed: 1, spin: 1.12 },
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

function goldEnabled() {
  return GOLD_TINT && GOLD_TINT_MIX > 0;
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

function rgba(c, a) {
  return `rgba(${c.r},${c.g},${c.b},${a})`;
}

function readThemePalette(el) {
  const styles = getComputedStyle(el || document.documentElement);
  const main = parseCssColor(styles.getPropertyValue('--text-main'));
  const sub = parseCssColor(styles.getPropertyValue('--text-sub'));
  const dark = document.documentElement.getAttribute('data-theme') === 'dark';
  const ink = {
    r: Math.round(main.r * 0.58 + sub.r * 0.42),
    g: Math.round(main.g * 0.58 + sub.g * 0.42),
    b: Math.round(main.b * 0.58 + sub.b * 0.42),
  };
  const goldOn = goldEnabled();
  return {
    goldOn,
    dark,
    ink,
    highlight: goldOn ? GOLD_HIGHLIGHT : ink,
    mid: goldOn ? GOLD_MID : ink,
    shadow: goldOn ? GOLD_SHADOW : ink,
    alpha: goldOn
      ? (dark ? COIN_ALPHA_DARK : COIN_ALPHA_LIGHT)
      : (dark ? LINE_ALPHA_DARK : LINE_ALPHA_LIGHT),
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

function layerBucket(radius) {
  let best = LAYERS[0].radius;
  let bestD = Math.abs(radius - best);
  for (let i = 1; i < LAYERS.length; i += 1) {
    const d = Math.abs(radius - LAYERS[i].radius);
    if (d < bestD) {
      best = LAYERS[i].radius;
      bestD = d;
    }
  }
  return best;
}

/** 币体（圆钱 + 方孔透底 + 双层币缘）。不画字，便于主体翻面时字另层正立。 */
function drawCashBody(ctx, r, palette, lineW) {
  const hole = r * HOLE_HALF_RATIO;
  const { highlight, mid, shadow, goldOn, ink } = palette;

  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';

  if (goldOn) {
    const grd = ctx.createRadialGradient(-r * 0.28, -r * 0.34, r * 0.06, r * 0.14, r * 0.2, r);
    grd.addColorStop(0, rgba(highlight, 0.95));
    grd.addColorStop(0.42, rgba(mid, 0.78));
    grd.addColorStop(1, rgba(shadow, 0.9));
    ctx.beginPath();
    ctx.arc(0, 0, r, 0, Math.PI * 2);
    ctx.closePath();
    ctx.rect(-hole, -hole, hole * 2, hole * 2);
    ctx.fillStyle = grd;
    ctx.fill('evenodd');

    ctx.strokeStyle = rgba(highlight, 1);
    ctx.lineWidth = Math.max(lineW, r * 0.055);
    ctx.beginPath();
    ctx.arc(0, 0, r - ctx.lineWidth * 0.28, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = rgba(mid, 0.88);
    ctx.lineWidth = Math.max(0.7, r * 0.02);
    ctx.beginPath();
    ctx.arc(0, 0, r * INNER_RIM_RATIO, 0, Math.PI * 2);
    ctx.stroke();

    const pad = r * HOLE_FRAME_PAD;
    ctx.strokeStyle = rgba(highlight, 0.92);
    ctx.lineWidth = Math.max(0.75, r * 0.028);
    ctx.strokeRect(-hole - pad, -hole - pad, (hole + pad) * 2, (hole + pad) * 2);
    return;
  }

  ctx.beginPath();
  ctx.arc(0, 0, r, 0, Math.PI * 2);
  ctx.closePath();
  ctx.rect(-hole, -hole, hole * 2, hole * 2);
  ctx.fillStyle = rgba(ink, 0.16);
  ctx.fill('evenodd');

  ctx.strokeStyle = rgba(ink, 1);
  ctx.lineWidth = Math.max(lineW * 0.9, r * 0.045);
  ctx.beginPath();
  ctx.arc(0, 0, r - ctx.lineWidth * 0.3, 0, Math.PI * 2);
  ctx.stroke();

  ctx.lineWidth = Math.max(0.65, r * 0.02);
  ctx.beginPath();
  ctx.arc(0, 0, r * INNER_RIM_RATIO, 0, Math.PI * 2);
  ctx.stroke();

  const pad = r * HOLE_FRAME_PAD;
  ctx.strokeRect(-hole - pad, -hole - pad, (hole + pad) * 2, (hole + pad) * 2);
}

function drawCashChars(ctx, r, palette, layerAlpha) {
  const fontSize = r * 2 * CHAR_SIZE_RATIO;
  const orbit = r * CHAR_ORBIT_RATIO;
  const a = Math.min(1, palette.alpha * layerAlpha * 1.2);
  const fill = palette.goldOn
    ? rgba(palette.shadow, a)
    : rgba(palette.ink, a);

  ctx.font = `${Math.max(8, fontSize)}px ${CHAR_FONT_STACK}`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillStyle = fill;
  ctx.lineJoin = 'round';
  ctx.lineWidth = Math.max(0.35, fontSize * 0.035);
  ctx.strokeStyle = palette.goldOn
    ? rgba(palette.mid, a * 0.35)
    : rgba(palette.ink, a * 0.28);

  const glyphs = [
    [CASH_CHARS.top, 0, -orbit],
    [CASH_CHARS.bottom, 0, orbit],
    [CASH_CHARS.left, -orbit, 0],
    [CASH_CHARS.right, orbit, 0],
  ];
  for (let i = 0; i < glyphs.length; i += 1) {
    const [ch, x, y] = glyphs[i];
    ctx.strokeText(ch, x, y);
    ctx.fillText(ch, x, y);
  }
}

function buildSprite(radius, palette, lineW) {
  const dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP);
  const pad = 3;
  const css = (radius + pad) * 2;
  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil(css * dpr);
  canvas.height = Math.ceil(css * dpr);
  const cctx = canvas.getContext('2d');
  cctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  cctx.translate(radius + pad, radius + pad);
  drawCashBody(cctx, radius, palette, lineW);
  return { canvas, pad, radius };
}

function drawCoin(ctx, coin, palette, alphaScale, getSprite) {
  const flip = Math.cos(coin.angle);
  const sx = Math.max(FLIP_MIN, Math.abs(flip));
  const r = coin.radius;
  const spr = getSprite(r);
  const dest = (spr.radius + spr.pad) * 2 * (r / spr.radius);

  ctx.save();
  ctx.translate(coin.x, coin.y);
  ctx.scale(sx, 1);
  ctx.globalAlpha = palette.alpha * coin.alpha * alphaScale;
  ctx.drawImage(spr.canvas, -dest / 2, -dest / 2, dest, dest);
  ctx.restore();

  if (flip >= 0 && r >= CHARS_MIN_RADIUS) {
    ctx.save();
    ctx.translate(coin.x, coin.y);
    ctx.scale(sx, 1);
    drawCashChars(ctx, r, palette, coin.alpha * alphaScale);
    ctx.restore();
  }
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
    let palette = readThemePalette(wrap);
    let lastT = 0;
    let reduced = prefersReducedMotion();
    const mouse = { x: 0, y: 0, tx: 0, ty: 0, active: false };
    const sprites = new Map();

    function lineWidthNow() {
      return isMobileView() ? LINE_WIDTH_MOBILE : LINE_WIDTH;
    }

    function resetSprites() {
      sprites.clear();
    }

    function getSprite(radius) {
      const bucket = layerBucket(radius);
      let spr = sprites.get(bucket);
      if (!spr) {
        spr = buildSprite(bucket, palette, lineWidthNow());
        sprites.set(bucket, spr);
      }
      return spr;
    }

    function paintFrame(alphaScale) {
      const dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, cssW, cssH);
      for (let i = 0; i < coins.length; i += 1) {
        drawCoin(ctx, coins[i], palette, alphaScale, getSprite);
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
      palette = readThemePalette(wrap);
      resetSprites();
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
      palette = readThemePalette(wrap);
      resetSprites();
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
      resetSprites();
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
