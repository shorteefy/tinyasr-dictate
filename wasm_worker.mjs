import { parentPort, workerData } from "node:worker_threads";

const { mod, memory, ctl, top, tls, spin } = workerData;
const inst = new WebAssembly.Instance(mod, {
  env: {
    memory,
    now: () => performance.now() / 1000,
    parallel_for: () => {
      throw new Error("nested parallel step");
    },
  },
});
const e = inst.exports;
e.__stack_pointer.value = top;
e.__wasm_init_tls(tls);
parentPort.postMessage("up");

const runTask = e.tinyasr_web_task;
let seen = 0;

for (;;) {
  for (let k = 0; Atomics.load(ctl, 0) === seen; k++) {
    if (k > spin) Atomics.wait(ctl, 0, seen);
  }
  seen = Atomics.load(ctl, 0);
  if (Atomics.load(ctl, 6) === 1) break; // shutdown signal
  const n = ctl[1];
  const task = ctl[4];
  const ctx = ctl[5];
  for (;;) {
    const i = Atomics.add(ctl, 2, 1);
    if (i >= n) break;
    runTask(task, ctx, i);
  }
  Atomics.add(ctl, 3, 1);
  Atomics.notify(ctl, 3);
}
