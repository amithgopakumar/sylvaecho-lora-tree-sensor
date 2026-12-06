/* Forest sounds for the "Now hearing" card, synthesized in the browser (Web Audio).
 *
 * A node never sends audio: LoRa packets are 59 bytes, so it analyses its trunk
 * microphone on board and reports scores (bird song, pollinator buzz, chainsaw,
 * borer clicks). These sounds are made here from those detections, so the dashboard
 * can be listened to; they are not recordings.
 *
 * Browsers start audio only after a click, so unlockAudio() is called from one. */

type Voice = { stop: () => void };

let ctx: AudioContext | null = null;
let master: GainNode | null = null;
let noise: AudioBuffer | null = null;
let current: Voice | null = null;

export const audioUnlocked = () => !!ctx && ctx.state === "running";

export async function unlockAudio(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (!ctx) {
    const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return false;
    ctx = new AC();
    master = ctx.createGain();
    master.gain.value = 0.55;
    master.connect(ctx.destination);
    noise = ctx.createBuffer(1, ctx.sampleRate * 2, ctx.sampleRate);
    const d = noise.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
  }
  if (ctx.state !== "running") await ctx.resume().catch(() => undefined);
  return ctx.state === "running";
}

export function stopSound() {
  current?.stop();
  current = null;
}

const rand = (a: number, b: number) => a + Math.random() * (b - a);

/** Play the sound for a highlight kind for about `secs` seconds (replaces the one playing). */
export function playSound(kind: string, secs = 5.5) {
  if (!ctx || !master || !noise || ctx.state !== "running") return;
  stopSound();
  const c = ctx;
  const t0 = c.currentTime + 0.05;
  const end = t0 + secs;
  const out = c.createGain();
  out.connect(master);
  /* fade in and out so nothing clicks */
  out.gain.setValueAtTime(0, t0);
  out.gain.linearRampToValueAtTime(1, t0 + 0.25);
  out.gain.setValueAtTime(1, end - 0.6);
  out.gain.linearRampToValueAtTime(0, end);

  const nodes: AudioScheduledSourceNode[] = [];
  const osc = (type: OscillatorType, f: number) => {
    const o = c.createOscillator();
    o.type = type;
    o.frequency.value = f;
    nodes.push(o);
    return o;
  };
  const noiseSrc = () => {
    const s = c.createBufferSource();
    s.buffer = noise;
    s.loop = true;
    s.loopStart = Math.random();
    nodes.push(s);
    return s;
  };
  const filter = (type: BiquadFilterType, f: number, q = 1) => {
    const b = c.createBiquadFilter();
    b.type = type;
    b.frequency.value = f;
    b.Q.value = q;
    return b;
  };
  const gain = (v: number) => {
    const g = c.createGain();
    g.gain.value = v;
    return g;
  };
  /* a short sound: source -> envelope -> out */
  const blip = (src: AudioScheduledSourceNode & AudioNode, at: number, len: number, peak: number, chain: AudioNode[] = []) => {
    const env = c.createGain();
    env.gain.setValueAtTime(0, at);
    env.gain.linearRampToValueAtTime(peak, at + Math.min(0.01, len / 3));
    env.gain.exponentialRampToValueAtTime(0.0001, at + len);
    let n: AudioNode = src;
    for (const f of chain) { n.connect(f); n = f; }
    n.connect(env).connect(out);
    src.start(at);
    src.stop(at + len + 0.05);
  };

  switch (kind) {
    case "bird": {
      /* chirps and trills between 2.5 and 5 kHz */
      for (let t = t0 + 0.1; t < end - 0.4; t += rand(0.15, 0.6)) {
        const trill = Math.random() < 0.35 ? Math.floor(rand(3, 7)) : 1;
        const f0 = rand(2600, 4600);
        for (let k = 0; k < trill; k++) {
          const at = t + k * 0.055;
          const len = trill > 1 ? 0.045 : rand(0.06, 0.16);
          const o = osc("sine", f0);
          o.frequency.setValueAtTime(f0 * rand(0.8, 1.05), at);
          o.frequency.exponentialRampToValueAtTime(f0 * rand(1.1, 1.5), at + len);
          blip(o, at, len, rand(0.12, 0.22));
        }
        if (trill > 1) t += trill * 0.055;
      }
      break;
    }
    case "buzz": {
      /* two bees: wingbeat around 220 Hz, wobbling as they move about */
      for (const f of [220, 236]) {
        const o = osc("sawtooth", f);
        const wob = osc("sine", rand(0.2, 0.5));
        const wobAmt = gain(14);
        wob.connect(wobAmt).connect(o.frequency);
        const trem = osc("sine", rand(8, 12));
        const tremAmt = gain(0.06);
        const g = gain(0.09);
        trem.connect(tremAmt).connect(g.gain);
        o.connect(filter("bandpass", 450, 1.5)).connect(g).connect(out);
        for (const n of [o, wob, trem]) { n.start(t0); n.stop(end + 0.1); }
      }
      break;
    }
    case "rain": {
      const s = noiseSrc();
      s.connect(filter("highpass", 500)).connect(filter("lowpass", 7000)).connect(gain(0.28)).connect(out);
      s.start(t0);
      s.stop(end + 0.1);
      /* drops on leaves */
      for (let t = t0; t < end; t += rand(0.02, 0.09)) {
        blip(noiseSrc(), t, rand(0.01, 0.03), rand(0.08, 0.3), [filter("bandpass", rand(1800, 5000), 4)]);
      }
      break;
    }
    case "saw": {
      /* two-stroke engine: idle, rev, cut */
      const o = osc("sawtooth", 55);
      o.frequency.setValueAtTime(55, t0);
      o.frequency.linearRampToValueAtTime(130, t0 + 1.2);
      for (let t = t0 + 1.2; t < end; t += 0.5) o.frequency.linearRampToValueAtTime(rand(115, 140), t + 0.5);
      const shape = c.createWaveShaper();
      const curve = new Float32Array(1024);
      for (let i = 0; i < curve.length; i++) { const x = (i / curve.length) * 2 - 1; curve[i] = Math.tanh(4 * x); }
      shape.curve = curve;
      o.connect(shape).connect(filter("lowpass", 2500)).connect(gain(0.22)).connect(out);
      o.start(t0);
      o.stop(end + 0.1);
      const s = noiseSrc();
      s.connect(filter("bandpass", 2200, 2)).connect(gain(0.08)).connect(out);
      s.start(t0 + 1);
      s.stop(end + 0.1);
      break;
    }
    case "borer": {
      /* larvae chewing: sparse dry clicks in a quiet night */
      for (let t = t0; t < end; t += rand(0.06, 0.45)) {
        blip(noiseSrc(), t, 0.004, rand(0.3, 0.6), [filter("bandpass", rand(3000, 6000), 6)]);
      }
      break;
    }
    case "tilt": {
      /* wood creaking under strain, then a crack */
      const o = osc("sawtooth", 75);
      for (let t = t0; t < end - 1; t += 0.4) o.frequency.linearRampToValueAtTime(rand(60, 95), t + 0.4);
      const g = gain(0);
      const stick = osc("square", 14);
      const stickAmt = gain(0.08);
      stick.connect(stickAmt).connect(g.gain);
      o.connect(filter("bandpass", 320, 6)).connect(g).connect(out);
      for (const n of [o, stick]) { n.start(t0); n.stop(end - 0.9); }
      blip(noiseSrc(), end - 1.1, 0.35, 0.7, [filter("lowpass", 1200)]);
      break;
    }
    case "security": {
      /* two-tone alert */
      for (let i = 0; i < 8; i++) blip(osc("square", i % 2 ? 660 : 880), t0 + i * 0.3, 0.22, 0.08);
      break;
    }
    default:
      break;
  }

  const voice: Voice = {
    stop: () => {
      const now = c.currentTime;
      out.gain.cancelScheduledValues(now);
      out.gain.setTargetAtTime(0, now, 0.05);
      for (const n of nodes) { try { n.stop(now + 0.3); } catch { /* already stopped */ } }
      setTimeout(() => out.disconnect(), 500);
    },
  };
  current = voice;
  setTimeout(() => { if (current === voice) current = null; }, (secs + 0.5) * 1000);
}

/* Development only: window.__playSound("bird") etc. from the browser console. */
if (process.env.NODE_ENV !== "production" && typeof window !== "undefined") {
  (window as unknown as { __playSound?: typeof playSound }).__playSound = playSound;
}
