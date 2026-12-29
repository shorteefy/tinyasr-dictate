import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import readline from "node:readline";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";
import { Worker } from "node:worker_threads";

const BASE_DIR = path.dirname(fileURLToPath(import.meta.url));

function loadConfig() {
  const cfgPath = path.join(BASE_DIR, "config.json");
  if (fs.existsSync(cfgPath)) return JSON.parse(fs.readFileSync(cfgPath, "utf8"));
  return JSON.parse(fs.readFileSync(path.join(BASE_DIR, "config.example.json"), "utf8"));
}

function readModelBytes(relPath) {
  const full = path.isAbsolute(relPath) ? relPath : path.join(BASE_DIR, relPath);
  const raw = fs.readFileSync(full);
  return full.endsWith(".gz") ? zlib.gunzipSync(raw) : raw;
}

const config = loadConfig();
const tBoot = performance.now();

let MEM;
let helpers = [];
let ctl = null;
let runTask = null;
let H = 0;
const SPIN = 2000;

function parallel_for(n, task, ctx) {
  ctl[1] = n;
  ctl[4] = task;
  ctl[5] = ctx;
  Atomics.store(ctl, 2, 0);
  Atomics.store(ctl, 3, 0);
  Atomics.add(ctl, 0, 1);
  Atomics.notify(ctl, 0);
  for (;;) {
    const i = Atomics.add(ctl, 2, 1);
    if (i >= n) break;
    runTask(task, ctx, i);
  }
  for (let k = 0, done; (done = Atomics.load(ctl, 3)) < H; k++) {
    if (k > SPIN) Atomics.wait(ctl, 3, done, 1);
  }
}

async function instantiateWasm() {
  const now = () => performance.now() / 1000;
  const requestedThreads = Number(config.threads) || Math.min(4, Math.max(1, Math.floor(os.cpus().length / 2)));

  // Try multi-threaded WASM first (major speedup on multi-core Snapdragon/x64 CPUs)
  if (requestedThreads > 1) {
    for (const [label, fileName] of [
      ["mt-relaxed-simd", "tinyasr-mt-relaxed.wasm"],
      ["mt-simd128", "tinyasr-mt.wasm"],
    ]) {
      const mtPath = path.join(BASE_DIR, "models", fileName);
      if (!fs.existsSync(mtPath)) continue;
      const spawned = [];
      try {
        MEM = new WebAssembly.Memory({ initial: 1024, maximum: 16384, shared: true });
        ctl = new Int32Array(new SharedArrayBuffer(64)); // step, n, next, done, task, ctx, quit
        const mod = new WebAssembly.Module(fs.readFileSync(mtPath));
        const ex = new WebAssembly.Instance(mod, { env: { memory: MEM, now, parallel_for } }).exports;
        runTask = ex.tinyasr_web_task;
        if (!runTask) throw new Error("missing tinyasr_web_task");

        const STACK = 1 << 20; // 1 MiB stack per helper
        const workerScript = path.join(BASE_DIR, "wasm_worker.mjs");
        await new Promise((resolve, reject) => {
          let up = 0;
          const timer = setTimeout(() => reject(new Error("worker startup timeout")), 8000);
          for (let k = 1; k < requestedThreads; k++) {
            const top = ex.tinyasr_alloc(STACK) + STACK;
            const tls = ex.tinyasr_alloc(ex.__tls_size.value);
            const w = new Worker(workerScript, {
              workerData: { mod, memory: MEM, ctl, top, tls, spin: SPIN },
            });
            spawned.push(w);
            w.on("error", (err) => {
              clearTimeout(timer);
              reject(err);
            });
            w.on("message", () => {
              if (++up === requestedThreads - 1) {
                clearTimeout(timer);
                resolve();
              }
            });
          }
        });
        helpers = spawned;
        H = helpers.length;
        return { ex, variant: label, threads: H + 1 };
      } catch {
        for (const w of spawned) {
          try {
            await w.terminate();
          } catch {}
        }
        helpers = [];
        H = 0;
        runTask = null;
      }
    }
  }

  // Fallback to single-threaded WASM
  for (const [label, fileName] of [
    ["relaxed-simd", "tinyasr-relaxed.wasm"],
    ["simd128", "tinyasr.wasm"],
  ]) {
    const filePath = path.join(BASE_DIR, "models", fileName);
    if (!fs.existsSync(filePath)) continue;
    try {
      const mod = new WebAssembly.Module(fs.readFileSync(filePath));
      const ex = new WebAssembly.Instance(mod, { env: { now } }).exports;
      MEM = ex.memory;
      return { ex, variant: label, threads: 1 };
    } catch {
      // try next
    }
  }
  throw new Error("Could not load any tinyasr WASM binary from models/");
}

const { ex, variant, threads } = await instantiateWasm();
const decoder = new TextDecoder("utf-8");
const encoder = new TextEncoder();

const memBytes = () => new Uint8Array(MEM.buffer);

function readCStr(ptr) {
  if (!ptr) return "";
  const m = memBytes();
  let end = ptr;
  while (m[end] !== 0) end++;
  return decoder.decode(m.slice(ptr, end));
}

function allocBytes(u8) {
  const ptr = ex.tinyasr_alloc(u8.length);
  memBytes().set(u8, ptr);
  return [ptr, u8.length];
}

function allocCStr(s) {
  return allocBytes(encoder.encode(s + "\0"));
}

function freeBuf([ptr, len]) {
  ex.tinyasr_dealloc(ptr, len);
}

function pcmB64ToFloat32(pcmB64) {
  const buf = Buffer.from(pcmB64, "base64");
  const nSamples = Math.floor(buf.length / 2);
  const f32 = new Float32Array(nSamples);
  for (let i = 0; i < nSamples; i++) {
    f32[i] = buf.readInt16LE(i * 2) / 32768.0;
  }
  return f32;
}

function formatWords(words) {
  let out = "";
  for (const w of words || []) {
    const t = typeof w === "string" ? w : (w.text ?? "");
    if (!t) continue;
    if (!out || (w && w.join) || out.endsWith("\n") || out.endsWith(" ")) {
      out += t;
    } else {
      out += " " + t;
    }
  }
  return out.trim();
}

let modelPtr = 0;
let loadedModelPath = "";
let sessionPtr = 0;
let filePtr = 0;

function loadModel(modelRelPath, vadRelPath) {
  if (sessionPtr) {
    ex.tinyasr_session_free(sessionPtr);
    sessionPtr = 0;
  }
  if (filePtr) {
    ex.tinyasr_file_free(filePtr);
    filePtr = 0;
  }
  if (modelPtr) {
    ex.tinyasr_free(modelPtr);
    modelPtr = 0;
  }
  const asrBytes = readModelBytes(modelRelPath);
  const vadBytes = readModelBytes(vadRelPath);
  const a = allocBytes(asrBytes);
  const v = allocBytes(vadBytes);
  const errPtr = ex.tinyasr_alloc(512);
  memBytes()[errPtr] = 0;

  const m = ex.tinyasr_load(a[0], a[1], v[0], v[1], errPtr, 512);
  freeBuf(a);
  freeBuf(v);
  const errMsg = readCStr(errPtr);
  ex.tinyasr_dealloc(errPtr, 512);

  if (!m) {
    throw new Error(`tinyasr_load failed: ${errMsg || "unknown error"}`);
  }
  if (H > 0) {
    ex.tinyasr_set_parallel_for(m, ex.tinyasr_web_parallel_for(), 0, H + 1);
  }
  modelPtr = m;
  loadedModelPath = modelRelPath;

  const langCount = ex.tinyasr_lang_count(m);
  const langs = [];
  for (let i = 0; i < langCount; i++) {
    langs.push(readCStr(ex.tinyasr_lang(m, i)));
  }
  return langs;
}

// --- Streaming File API (best for Wispr-style paste-at-end: ZERO wasted partial re-decodes!) ---
function drainFile(f) {
  const words = [];
  for (;;) {
    const rPtr = ex.tinyasr_file_next(f);
    if (!rPtr) break;
    const chunk = JSON.parse(readCStr(rPtr));
    if (Array.isArray(chunk)) words.push(...chunk);
  }
  return formatWords(words);
}

function fileStart(lang, beam, contextWords) {
  if (filePtr) {
    ex.tinyasr_file_free(filePtr);
    filePtr = 0;
  }
  const langBuf = allocCStr(lang || config.language || "en");
  const errPtr = ex.tinyasr_alloc(512);
  memBytes()[errPtr] = 0;
  const f = ex.tinyasr_file_new(modelPtr, langBuf[0], beam ?? config.beam ?? 1, errPtr, 512);
  freeBuf(langBuf);
  const errMsg = readCStr(errPtr);
  ex.tinyasr_dealloc(errPtr, 512);
  if (!f) throw new Error(`tinyasr_file_new failed: ${errMsg || "unknown error"}`);
  if (contextWords && contextWords.trim()) {
    const ctxBuf = allocCStr(contextWords.trim());
    ex.tinyasr_file_set_context(f, ctxBuf[0], 0, 0, 1.5);
    freeBuf(ctxBuf);
  }
  filePtr = f;
  return {};
}

function filePush(pcmB64) {
  if (!filePtr) return { committed: "" };
  const f32 = pcmB64ToFloat32(pcmB64);
  if (f32.length === 0) return { committed: "" };
  const p = ex.tinyasr_alloc(f32.length * 4);
  new Float32Array(MEM.buffer, p, f32.length).set(f32);
  try {
    ex.tinyasr_file_push(filePtr, p, f32.length);
  } finally {
    ex.tinyasr_dealloc(p, f32.length * 4);
  }
  return { committed: drainFile(filePtr) };
}

function fileFinish() {
  if (!filePtr) return { committed: "", finish_ms: 0 };
  const t0 = performance.now();
  ex.tinyasr_file_finish(filePtr);
  const committed = drainFile(filePtr);
  ex.tinyasr_file_free(filePtr);
  filePtr = 0;
  return {
    committed,
    finish_ms: Math.round(performance.now() - t0),
    rss_mb: Number((process.memoryUsage().rss / (1024 * 1024)).toFixed(1)),
  };
}

function fileCancel() {
  if (filePtr) {
    ex.tinyasr_file_free(filePtr);
    filePtr = 0;
  }
  return {};
}

// --- Live Session API (for direct/sentence streaming modes) ---
function parseSessionEvents(jsonStr) {
  if (!jsonStr) return { committed: "", partial: "", has_partial: false };
  const events = JSON.parse(jsonStr);
  const committedParts = [];
  let partial = "";
  let hasPartial = false;

  for (const ev of events) {
    if (ev.type === "commit" && Array.isArray(ev.words)) {
      const txt = formatWords(ev.words);
      if (txt) committedParts.push(txt);
    } else if (ev.type === "partial") {
      hasPartial = true;
      const openTxt = formatWords(ev.open || []);
      const tailTxt = formatWords(ev.tail || []);
      partial = [openTxt, tailTxt].filter(Boolean).join(" ").trim();
    }
  }
  return { committed: committedParts.join(" ").trim(), partial, has_partial: hasPartial };
}

function sessionStart(lang, beam, contextWords, lowCpu = 1) {
  if (sessionPtr) {
    ex.tinyasr_session_free(sessionPtr);
    sessionPtr = 0;
  }
  const langBuf = allocCStr(lang || config.language || "en");
  const errPtr = ex.tinyasr_alloc(512);
  memBytes()[errPtr] = 0;
  const s = ex.tinyasr_session_new(
    modelPtr,
    langBuf[0],
    ex.tinyasr_clock(),
    beam ?? config.beam ?? 1,
    lowCpu ? 1 : 0,
    errPtr,
    512
  );
  freeBuf(langBuf);
  const errMsg = readCStr(errPtr);
  ex.tinyasr_dealloc(errPtr, 512);
  if (!s) throw new Error(`tinyasr_session_new failed: ${errMsg || "unknown error"}`);
  if (contextWords && contextWords.trim()) {
    const ctxBuf = allocCStr(contextWords.trim());
    ex.tinyasr_session_set_context(s, ctxBuf[0], 0, 0, 1.5);
    freeBuf(ctxBuf);
  }
  sessionPtr = s;
  return { chunk_ms: ex.tinyasr_chunk_ms(modelPtr) };
}

function sessionPush(pcmB64) {
  if (!sessionPtr) return { committed: "", partial: "", has_partial: false };
  const f32 = pcmB64ToFloat32(pcmB64);
  if (f32.length === 0) return { committed: "", partial: "", has_partial: false };
  const p = ex.tinyasr_alloc(f32.length * 4);
  new Float32Array(MEM.buffer, p, f32.length).set(f32);
  let raw = "";
  try {
    raw = readCStr(ex.tinyasr_session_push(sessionPtr, p, f32.length));
  } finally {
    ex.tinyasr_dealloc(p, f32.length * 4);
  }
  return parseSessionEvents(raw);
}

function sessionFinish() {
  if (!sessionPtr) return { committed: "", partial: "", has_partial: false };
  const t0 = performance.now();
  const raw = readCStr(ex.tinyasr_session_finish(sessionPtr));
  ex.tinyasr_session_free(sessionPtr);
  sessionPtr = 0;
  const parsed = parseSessionEvents(raw);
  return {
    ...parsed,
    finish_ms: Math.round(performance.now() - t0),
    rss_mb: Number((process.memoryUsage().rss / (1024 * 1024)).toFixed(1)),
  };
}

function sessionCancel() {
  if (sessionPtr) {
    ex.tinyasr_session_free(sessionPtr);
    sessionPtr = 0;
  }
  return {};
}

function transcribeInt16Base64(pcmB64, lang, beam, contextWords) {
  const t0 = performance.now();
  const f32 = pcmB64ToFloat32(pcmB64);
  const nSamples = f32.length;
  if (nSamples < 1600) return { text: "", audio_sec: nSamples / 16000, elapsed_ms: 0, rtf: 0 };

  const langBuf = allocCStr(lang || config.language || "en");
  const errPtr = ex.tinyasr_alloc(512);
  memBytes()[errPtr] = 0;
  const f = ex.tinyasr_file_new(modelPtr, langBuf[0], beam ?? config.beam ?? 1, errPtr, 512);
  freeBuf(langBuf);
  const errMsg = readCStr(errPtr);
  ex.tinyasr_dealloc(errPtr, 512);
  if (!f) throw new Error(`tinyasr_file_new failed: ${errMsg || "unknown error"}`);
  if (contextWords && contextWords.trim()) {
    const ctxBuf = allocCStr(contextWords.trim());
    ex.tinyasr_file_set_context(f, ctxBuf[0], 0, 0, 1.5);
    freeBuf(ctxBuf);
  }

  const parts = [];
  const CHUNK = 80000;
  for (let off = 0; off < f32.length; off += CHUNK) {
    const slice = f32.subarray(off, Math.min(off + CHUNK, f32.length));
    const p = ex.tinyasr_alloc(slice.length * 4);
    new Float32Array(MEM.buffer, p, slice.length).set(slice);
    try {
      ex.tinyasr_file_push(f, p, slice.length);
    } finally {
      ex.tinyasr_dealloc(p, slice.length * 4);
    }
    const piece = drainFile(f);
    if (piece) parts.push(piece);
  }
  ex.tinyasr_file_finish(f);
  const tail = drainFile(f);
  if (tail) parts.push(tail);
  ex.tinyasr_file_free(f);

  const elapsedMs = performance.now() - t0;
  const audioSec = nSamples / 16000;
  return {
    text: parts.join(" ").trim(),
    audio_sec: Number(audioSec.toFixed(2)),
    elapsed_ms: Math.round(elapsedMs),
    rtf: Number((elapsedMs / 1000 / audioSec).toFixed(4)),
    rss_mb: Number((process.memoryUsage().rss / (1024 * 1024)).toFixed(1)),
  };
}

const supportedLangs = loadModel(config.model, config.vad_model);
if (typeof global.gc === "function") global.gc();
const bootMs = Math.round(performance.now() - tBoot);

process.stdout.write(
  JSON.stringify({
    event: "ready",
    variant,
    threads,
    model: loadedModelPath,
    langs: supportedLangs,
    boot_ms: bootMs,
    rss_mb: Number((process.memoryUsage().rss / (1024 * 1024)).toFixed(1)),
  }) + "\n"
);

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", async (line) => {
  if (!line.trim()) return;
  let req;
  try {
    req = JSON.parse(line);
  } catch (e) {
    process.stdout.write(JSON.stringify({ ok: false, error: `Invalid JSON: ${e.message}` }) + "\n");
    return;
  }

  try {
    if (req.cmd === "file_start") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...fileStart(req.lang, req.beam, req.context_words) }) + "\n");
    } else if (req.cmd === "file_push") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...filePush(req.pcm_b64) }) + "\n");
    } else if (req.cmd === "file_finish") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...fileFinish() }) + "\n");
    } else if (req.cmd === "file_cancel") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...fileCancel() }) + "\n");
    } else if (req.cmd === "session_start") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...sessionStart(req.lang, req.beam, req.context_words, req.low_cpu ?? 1) }) + "\n");
    } else if (req.cmd === "session_push") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...sessionPush(req.pcm_b64) }) + "\n");
    } else if (req.cmd === "session_finish") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...sessionFinish() }) + "\n");
    } else if (req.cmd === "session_cancel") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...sessionCancel() }) + "\n");
    } else if (req.cmd === "transcribe") {
      process.stdout.write(JSON.stringify({ id: req.id, ok: true, ...transcribeInt16Base64(req.pcm_b64, req.lang, req.beam, req.context_words) }) + "\n");
    } else if (req.cmd === "quit") {
      if (ctl && H > 0) {
        Atomics.store(ctl, 6, 1);
        Atomics.add(ctl, 0, 1);
        Atomics.notify(ctl, 0);
      }
      process.exit(0);
    } else {
      process.stdout.write(JSON.stringify({ id: req.id, ok: false, error: `Unknown cmd: ${req.cmd}` }) + "\n");
    }
  } catch (err) {
    process.stdout.write(
      JSON.stringify({ id: req.id, ok: false, error: String(err && err.message ? err.message : err) }) + "\n"
    );
  }
});
