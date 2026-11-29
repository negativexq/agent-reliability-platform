import { useEffect, useRef } from "react";

/**
 * A temple portico on a hilltop at dusk, raymarched in the browser and printed as a two-ink
 * halftone: one dot per cell, its size set by the light there. Columns recede on the left; the
 * right is open sky falling to a hazy mountain ridge, where the sign-in sheet sits.
 *
 * The geometry is traced once per size, in one go, and the print fades in whole; afterwards only
 * the light moves (a slow drift that leans toward the pointer), with shadows re-traced a slice of
 * rows per frame. `phase` drives the sign-in moments: the print breathes while the server checks,
 * every dot swells to ink when access is granted, rows glitch when it is denied.
 * With reduced motion the scene renders once and stays still.
 */

export type Phase = "idle" | "busy" | "granted" | "denied";

const clamp = (v: number, a: number, b: number) => (v < a ? a : v > b ? b : v);

// ---- scene ---------------------------------------------------------------------------------------

function box(px: number, py: number, pz: number, bx: number, by: number, bz: number) {
  const qx = Math.abs(px) - bx, qy = Math.abs(py) - by, qz = Math.abs(pz) - bz;
  const out = Math.hypot(Math.max(qx, 0), Math.max(qy, 0), Math.max(qz, 0));
  return out + Math.min(Math.max(qx, qy, qz), 0);
}

const ROW_X = -2.2;                 // the colonnade runs along +z at this x
const COLS_Z = [0, 1.75, 3.5, 5.25, 7.0];
const BASE = 1.3, TOP = 5.1;        // shaft from the podium to the capital

function column(px: number, py: number, pz: number) {
  const r = Math.hypot(px, pz);
  if (r > 1.2) return r - 0.95; // cheap bound away from the column
  const t = clamp((py - BASE) / (TOP - BASE), 0, 1);
  const flute = 0.03 * Math.abs(Math.sin(Math.atan2(pz, px) * 10));
  const shaft = Math.max((r - (0.4 - 0.06 * t) + flute) * 0.85, Math.abs(py - (BASE + TOP) / 2) - (TOP - BASE) / 2);
  const e = clamp((py - TOP) / 0.25, 0, 1);
  const echinus = Math.max((r - (0.36 + 0.2 * Math.sqrt(e))) * 0.8, Math.abs(py - TOP - 0.125) - 0.125);
  const abacus = box(px, py - TOP - 0.33, pz, 0.6, 0.08, 0.6);
  const plinth = box(px, py - BASE - 0.08, pz, 0.55, 0.08, 0.55);
  return Math.min(shaft, echinus, abacus, plinth);
}

function scene(x: number, y: number, z: number): number {
  // The hilltop: a rock shelf the temple stands on, falling away to the valley on the right.
  let d = box(x + 4.5, y + 4, z - 4, 4.2, 4, 12) - 0.05;
  // Podium (three courses) under the colonnade.
  d = Math.min(d, box(x - ROW_X, y - 0.22, z - 3.5, 1.35, 0.22, 4.6));
  d = Math.min(d, box(x - ROW_X, y - 0.66, z - 3.5, 1.15, 0.22, 4.4));
  d = Math.min(d, box(x - ROW_X, y - 1.07, z - 3.5, 0.95, 0.2, 4.2));
  // Columns (nearest first: the loop finds the closest in the common case).
  const lx = x - ROW_X;
  let cz = COLS_Z[0]!;
  for (const c of COLS_Z) if (Math.abs(z - c) < Math.abs(z - cz)) cz = c;
  d = Math.min(d, column(lx, y, z - cz));
  // Entablature: architrave, frieze with triglyph grooves, and a projecting cornice.
  d = Math.min(d, box(lx, y - 5.68, z - 3.5, 0.62, 0.25, 4.15));
  const frieze = box(lx, y - 6.15, z - 3.5, 0.6, 0.22, 4.1);
  const groove = Math.abs(((z + 0.22) % 0.44 + 0.44) % 0.44 - 0.22) - 0.03;
  d = Math.min(d, Math.max(frieze, -Math.max(groove, -(Math.abs(lx) - 0.56))));
  d = Math.min(d, box(lx, y - 6.48, z - 3.5, 0.78, 0.12, 4.3));
  return d;
}

// ---- noise ---------------------------------------------------------------------------------------

function hash(x: number, y: number) {
  const h = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
  return h - Math.floor(h);
}
function vnoise(x: number, y: number) {
  const ix = Math.floor(x), iy = Math.floor(y);
  const fx = x - ix, fy = y - iy;
  const ux = fx * fx * (3 - 2 * fx), uy = fy * fy * (3 - 2 * fy);
  const a = hash(ix, iy), b = hash(ix + 1, iy), c = hash(ix, iy + 1), e = hash(ix + 1, iy + 1);
  return a + (b - a) * ux + (c - a) * uy + (a - b - c + e) * ux * uy;
}
function fbm(x: number, y: number, oct = 4) {
  let v = 0, amp = 0.5;
  for (let i = 0; i < oct; i++) {
    v += amp * vnoise(x, y);
    x *= 2.03; y *= 2.03; amp *= 0.5;
  }
  return v;
}

// ---- tracing -------------------------------------------------------------------------------------

type Field = {
  cols: number; rows: number;
  hit: Uint8Array;
  pos: Float32Array; nrm: Float32Array;
  ao: Float32Array; tex: Float32Array; fog: Float32Array;
  sky: Float32Array;       // background brightness: gradient, haze, ridge
  shadow: Float32Array;
  done: number;
};

// A level camera with a shifted lens (horizon low in the frame), so columns stay vertical.
const CAM = [1.5, 1.7, -4.4];
const TARGET = [0.7, 1.7, 3.0];
const HORIZON = 0.8; // where the horizon falls, from the top

function camera(w: number, h: number, ax: number) {
  const fx = TARGET[0]! - CAM[0]!, fy = 0, fz = TARGET[2]! - CAM[2]!;
  const fl = Math.hypot(fx, fy, fz);
  const f = [fx / fl, fy / fl, fz / fl];
  const rl = Math.hypot(f[2]!, f[0]!);
  const right = [f[2]! / rl, 0, -f[0]! / rl];
  const up = [f[1]! * right[2]! - f[2]! * right[1]!, f[2]! * right[0]! - f[0]! * right[2]!, f[0]! * right[1]! - f[1]! * right[0]!];
  const focal = 1.75 * Math.min(1, w / h / 0.75);
  return { f, right, up, focal, ax };
}

/** Sky seen along a direction: dark at the zenith, pale at the horizon, a ridge and valley haze below. */
function skyAt(dx: number, dy: number, dz: number) {
  const az = Math.atan2(dx, dz);
  const ridge = -0.035 + 0.05 * fbm(az * 2.2 + 3, 0.5, 5) + 0.015 * Math.sin(az * 1.3);
  if (dy < ridge) {
    // Mountains: flat ink with a little haze, lighter toward their foot.
    const foot = clamp((ridge - dy) / 0.12, 0, 1);
    const city = dy < ridge - 0.05 ? 0.1 * fbm(az * 40, dy * 90, 2) : 0;
    return 0.2 + 0.14 * foot + city;
  }
  const g = clamp(dy * 1.7, 0, 1);
  const grad = 0.84 - 0.81 * Math.pow(g, 0.55);
  const cloud = Math.max(0, fbm(az * 3 + 11, dy * 14, 4) - 0.58) * (1 - g) * 0.5;
  return grad + cloud;
}

function traceRow(fd: Field, j: number, cw: number, ch: number, w: number, h: number, cam: ReturnType<typeof camera>) {
  const { f, right, up, focal, ax } = cam;
  for (let i = 0; i < fd.cols; i++) {
    const k = j * fd.cols + i;
    const sx = ((i + 0.5) * cw - w * ax) / (h * 0.5);
    const sy = (h * HORIZON - (j + 0.5) * ch) / (h * 0.5);
    let dx = f[0]! * focal + right[0]! * sx + up[0]! * sy;
    let dy = f[1]! * focal + right[1]! * sx + up[1]! * sy;
    let dz = f[2]! * focal + right[2]! * sx + up[2]! * sy;
    const dl = Math.hypot(dx, dy, dz);
    dx /= dl; dy /= dl; dz /= dl;
    fd.sky[k] = skyAt(dx, dy, dz);
    // The temple stands inside x < 0.4, y < 6.7, z < 16: stop marching once a ray leaves that.
    let tMax = 40;
    if (dx > 1e-4) tMax = Math.min(tMax, (0.4 - CAM[0]!) / dx);
    if (dy > 1e-4) tMax = Math.min(tMax, (6.7 - CAM[1]!) / dy);
    let t = 0.1, hit = false;
    for (let s = 0; s < 100 && t < tMax; s++) {
      const dd = scene(CAM[0]! + dx * t, CAM[1]! + dy * t, CAM[2]! + dz * t);
      if (dd < 0.0012 * t) { hit = true; break; }
      t += dd;
    }
    if (!hit) { fd.hit[k] = 0; continue; }
    const px = CAM[0]! + dx * t, py = CAM[1]! + dy * t, pz = CAM[2]! + dz * t;
    const e = 0.003;
    let nx = scene(px + e, py, pz) - scene(px - e, py, pz);
    let ny = scene(px, py + e, pz) - scene(px, py - e, pz);
    let nz = scene(px, py, pz + e) - scene(px, py, pz - e);
    const nl = Math.hypot(nx, ny, nz) || 1;
    nx /= nl; ny /= nl; nz /= nl;
    let occ = 0;
    for (let a = 1; a <= 5; a++) {
      const hh = 0.08 * a;
      occ += (hh - scene(px + nx * hh, py + ny * hh, pz + nz * hh)) / a;
    }
    fd.hit[k] = 1;
    fd.pos.set([px, py, pz], k * 3);
    fd.nrm.set([nx, ny, nz], k * 3);
    fd.ao[k] = clamp(1 - 1.5 * occ, 0.1, 1);
    // Weathered marble: streaks running down the stone, blotches on the rock.
    fd.tex[k] = py < 0.01 ? 0.6 + 0.5 * fbm(px * 1.5 + pz, py * 1.5) : 0.78 + 0.32 * fbm(px * 2 + pz * 2, py * 9, 3);
    fd.fog[k] = 1 - Math.exp(-Math.max(0, t - 9) * 0.05);
  }
}

function softShadow(px: number, py: number, pz: number, lx: number, ly: number, lz: number) {
  let res = 1, t = 0.04;
  for (let s = 0; s < 24 && t < 10; s++) {
    const h = scene(px + lx * t, py + ly * t, pz + lz * t);
    if (h < 0.001) return 0;
    res = Math.min(res, (8 * h) / t);
    t += clamp(h, 0.05, 0.7);
  }
  return clamp(res, 0, 1);
}

// ---- component -----------------------------------------------------------------------------------

/**
 * `ink`: the background ink (shadows); `paper`: the dot ink (light).
 * `anchor`: where across the canvas the view centre falls (0..1).
 */
export function HalftoneScene({ ink, paper, anchor = 0.5, phase = "idle", className }: {
  ink: string; paper: string; anchor?: number; phase?: Phase; className?: string;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const inks = useRef({ ink, paper });
  inks.current = { ink, paper };
  const phaseRef = useRef({ phase, since: 0 });
  if (phaseRef.current.phase !== phase) phaseRef.current = { phase, since: performance.now() };
  const redraw = useRef<() => void>(() => {});
  useEffect(() => redraw.current(), [ink, paper]);

  useEffect(() => {
    const canvas = ref.current!;
    const ctx = canvas.getContext("2d")!;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let raf = 0, fd: Field | null = null, w = 0, h = 0, cell = 0;
    let cam: ReturnType<typeof camera> | null = null;
    let pointer = 0, pointerTarget = 0, frame = 0, alive = true;
    const t0 = performance.now();

    const setup = () => {
      const rect = canvas.getBoundingClientRect();
      w = rect.width; h = rect.height;
      if (w < 2 || h < 2) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      cell = w < 600 ? 4.5 : 6;
      const cols = Math.ceil(w / cell), rows = Math.ceil(h / cell), n = cols * rows;
      fd = {
        cols, rows, hit: new Uint8Array(n), pos: new Float32Array(n * 3), nrm: new Float32Array(n * 3),
        ao: new Float32Array(n), tex: new Float32Array(n), fog: new Float32Array(n), sky: new Float32Array(n),
        shadow: new Float32Array(n).fill(1), done: 0,
      };
      cam = camera(w, h, anchor);
    };

    // Low evening sun from the right and slightly behind the viewer: the columns' faces catch it.
    const light = () => {
      const a = 0.35 + 0.12 * Math.sin(((performance.now() - t0) / 1000) * (Math.PI * 2 / 40)) + 0.25 * pointer;
      const lx = Math.cos(a), ly = 0.45, lz = -Math.sin(a) * 0.9;
      const l = Math.hypot(lx, ly, lz);
      return [lx / l, ly / l, lz / l] as const;
    };

    const lumAt = (k: number, lx: number, ly: number, lz: number) => {
      const sky = fd!.sky[k]!;
      if (!fd!.hit[k]) return sky;
      const nx = fd!.nrm[k * 3]!, ny = fd!.nrm[k * 3 + 1]!, nz = fd!.nrm[k * 3 + 2]!;
      const dif = Math.max(0, nx * lx + ny * ly + nz * lz) * fd!.shadow[k]!;
      const fill = 0.5 + 0.5 * ny;
      let v = fd!.ao[k]! * (0.03 + 0.8 * dif + 0.1 * fill) * fd!.tex[k]!;
      v = clamp(v, 0, 1) ** 1.1;
      return v + (sky - v) * fd!.fog[k]!;
    };

    const draw = () => {
      if (!fd) return;
      const [lx, ly, lz] = light();
      const now = performance.now();
      const { phase: ph, since } = phaseRef.current;
      const age = now - since;
      const breathe = ph === "busy" ? 0.1 * (0.5 - 0.5 * Math.cos((age / 900) * Math.PI * 2)) : 0;
      const swell = ph === "granted" ? clamp(age / 600, 0, 1) ** 2 : 0;
      const glitch = ph === "denied" ? Math.max(0, 1 - age / 520) : 0;
      ctx.fillStyle = inks.current.ink;
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = inks.current.paper;
      ctx.beginPath();
      const rMax = cell * 0.72; // neighbouring dots merge in the highlights, like a real screen
      for (let j = 0; j < fd.rows; j++) {
        const shift = glitch > 0 && hash(j >> 2, Math.floor(age / 45)) > 0.6 ? (hash(j + 7, Math.floor(age / 45)) - 0.5) * 70 * glitch : 0;
        const y = (j + 0.5) * cell;
        for (let i = 0; i < fd.cols; i++) {
          const k = j * fd.cols + i;
          let lum = lumAt(k, lx, ly, lz) + breathe;
          if (swell) lum += (1 - lum) * swell;
          if (lum <= 0.03) continue;
          const r = rMax * Math.sqrt(clamp(lum, 0, 1));
          const x = (i + 0.5) * cell + shift;
          ctx.moveTo(x + r, y);
          ctx.arc(x, y, r, 0, Math.PI * 2);
        }
      }
      ctx.fill();
    };
    redraw.current = draw;

    const shadowRows = (stride: number, offset: number) => {
      if (!fd) return;
      const [lx, ly, lz] = light();
      for (let j = offset; j < fd.done; j += stride) {
        for (let i = 0; i < fd.cols; i++) {
          const k = j * fd.cols + i;
          if (!fd.hit[k]) continue;
          const nx = fd.nrm[k * 3]!, ny = fd.nrm[k * 3 + 1]!, nz = fd.nrm[k * 3 + 2]!;
          if (nx * lx + ny * ly + nz * lz <= 0) { fd.shadow[k] = 0; continue; }
          fd.shadow[k] = softShadow(fd.pos[k * 3]! + nx * 0.01, fd.pos[k * 3 + 1]! + ny * 0.01, fd.pos[k * 3 + 2]! + nz * 0.01, lx, ly, lz);
        }
      }
    };

    const loop = () => {
      if (!alive || !fd || !cam) return;
      frame++;
      pointer += (pointerTarget - pointer) * 0.04;
      shadowRows(8, frame % 8);
      draw();
      raf = requestAnimationFrame(loop);
    };

    const onMove = (e: PointerEvent) => {
      pointerTarget = clamp(e.clientX / window.innerWidth - 0.5, -0.5, 0.5);
    };

    const start = () => {
      cancelAnimationFrame(raf);
      setup();
      if (!fd || !cam) return;
      for (let j = 0; j < fd.rows; j++) traceRow(fd, j, cell, cell, w, h, cam);
      fd.done = fd.rows;
      shadowRows(1, 0);
      draw();
      canvas.style.opacity = "1";
      if (!still) raf = requestAnimationFrame(loop);
    };

    let resizeTimer = 0;
    const ro = new ResizeObserver(() => {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(start, 120);
    });
    start();
    ro.observe(canvas);
    if (!still) window.addEventListener("pointermove", onMove);
    return () => {
      alive = false;
      cancelAnimationFrame(raf);
      ro.disconnect();
      window.clearTimeout(resizeTimer);
      window.removeEventListener("pointermove", onMove);
    };
  }, [anchor]);

  return <canvas ref={ref} className={className} style={{ opacity: 0, transition: "opacity 500ms ease-out" }} aria-hidden />;
}
