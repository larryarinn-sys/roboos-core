/**
 * TopBar — OS Global Status & Safety Control Bar
 * Displays System State, prominent red E-STOP + Reset Latch, Watchdog LED,
 * Active LLM Provider, Active Robot Manifest, Sim Speed, and App Dock toggles.
 */

export function createTopBar({
  onRun,
  onPause,
  onStep,
  onReset,
  onEstop,
  onClearEstop,
  onChangeSpeed,
  onToggleApp,
}) {
  const el = document.createElement('header');
  el.className =
    'h-12 bg-[#0d131b] border-b border-white/[0.08] px-3 flex items-center justify-between gap-2 shrink-0 overflow-x-auto';

  el.innerHTML = `
    <div class="flex items-center gap-2.5 shrink-0">
      <div class="flex items-center gap-1.5">
        <div class="w-6 h-6 rounded bg-cyan-500/20 border border-cyan-400/40 flex items-center justify-center font-mono font-bold text-xs text-cyan-300">R</div>
        <span class="font-semibold text-[13px] tracking-tight text-white">RoboOS <span class="text-cyan-400 font-mono text-[11px]">2.0</span></span>
      </div>

      <span id="topbar-state-pill" class="px-2 py-0.5 rounded font-mono text-[10.5px] font-semibold bg-slate-800 text-slate-200 border border-white/[0.08]">IDLE</span>

      <div class="flex items-center gap-1.5 px-2 py-0.5 rounded bg-[#141c27] border border-white/[0.07]" title="Layer 0 Deadman Watchdog">
        <span id="topbar-wd-led" class="w-2 h-2 rounded-full bg-emerald-400"></span>
        <span id="topbar-wd-text" class="text-[10.5px] font-mono text-slate-300">WD OK</span>
      </div>

      <span id="topbar-ws-pill" class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-amber-500/15 text-amber-300 border border-amber-500/30">WS ...</span>
    </div>

    <div class="flex items-center gap-1.5 shrink-0">
      <button id="topbar-btn-run" type="button" class="px-2.5 py-1 rounded bg-emerald-500 hover:bg-emerald-400 text-[#03120b] font-semibold text-[11px] transition-colors">&#9654; Run</button>
      <button id="topbar-btn-pause" type="button" class="px-2 py-1 rounded bg-amber-500/90 hover:bg-amber-400 text-[#180f02] font-semibold text-[11px] transition-colors">Pause</button>
      <button id="topbar-btn-step" type="button" class="px-2 py-1 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-slate-200 font-mono text-[11px]">Step</button>
      <button id="topbar-btn-reset" type="button" class="px-2 py-1 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-slate-200 text-[11px]">Reset</button>

      <div class="h-5 w-px bg-white/[0.1] mx-1"></div>

      <button id="topbar-btn-estop" type="button" class="px-3 py-1 rounded bg-rose-600 hover:bg-rose-500 text-white font-bold text-[11px] tracking-wider uppercase shadow shadow-rose-950/60 border border-rose-400/50 transition-colors">
        E-STOP
      </button>
      <button id="topbar-btn-clear-estop" type="button" class="hidden px-2.5 py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 font-mono text-[10.5px] border border-emerald-500/40 transition-colors">
        Reset Latch
      </button>
    </div>

    <div class="flex items-center gap-2 shrink-0">
      <span id="topbar-manifest-pill" class="hidden md:inline-flex px-2 py-0.5 rounded bg-[#141c27] border border-white/[0.07] text-[10.5px] font-mono text-cyan-300">dustbin-bot-v1</span>
      <span id="topbar-model-pill" class="hidden lg:inline-flex px-2 py-0.5 rounded bg-[#141c27] border border-white/[0.07] text-[10.5px] font-mono text-slate-300">local-bt</span>

      <select id="topbar-speed" class="bg-[#141c27] border border-white/[0.08] rounded px-1.5 py-0.5 text-[11px] font-mono text-slate-200 focus:outline-none">
        <option value="0.5">0.5x</option>
        <option value="1" selected>1.0x</option>
        <option value="2">2.0x</option>
        <option value="4">4.0x</option>
      </select>

      <div class="hidden xl:flex items-center gap-1 bg-[#090d13] border border-white/[0.07] rounded p-0.5">
        <button data-app-toggle="terminal" class="app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300">Term</button>
        <button data-app-toggle="viewport" class="app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300">View</button>
        <button data-app-toggle="inspector" class="app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300">Inspect</button>
        <button data-app-toggle="hardware" class="app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300">HW</button>
        <button data-app-toggle="skills" class="app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300">Skills</button>
      </div>
    </div>
  `;

  el.querySelector('#topbar-btn-run').addEventListener('click', onRun);
  el.querySelector('#topbar-btn-pause').addEventListener('click', onPause);
  el.querySelector('#topbar-btn-step').addEventListener('click', onStep);
  el.querySelector('#topbar-btn-reset').addEventListener('click', onReset);
  el.querySelector('#topbar-btn-estop').addEventListener('click', onEstop);
  el.querySelector('#topbar-btn-clear-estop').addEventListener('click', onClearEstop);

  const speedSelect = el.querySelector('#topbar-speed');
  speedSelect.addEventListener('change', (e) => onChangeSpeed(Number(e.target.value)));

  el.querySelectorAll('.app-dock-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const appId = btn.dataset.appToggle;
      if (onToggleApp) {
        const visible = onToggleApp(appId);
        btn.className = visible
          ? 'app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono bg-cyan-500/15 text-cyan-300'
          : 'app-dock-btn px-1.5 py-0.5 rounded text-[10px] font-mono text-slate-500 hover:text-slate-300';
      }
    });
  });

  const statePill = el.querySelector('#topbar-state-pill');
  const wdLed = el.querySelector('#topbar-wd-led');
  const wdText = el.querySelector('#topbar-wd-text');
  const wsPill = el.querySelector('#topbar-ws-pill');
  const clearEstopBtn = el.querySelector('#topbar-btn-clear-estop');
  const estopBtn = el.querySelector('#topbar-btn-estop');
  const manifestPill = el.querySelector('#topbar-manifest-pill');
  const modelPill = el.querySelector('#topbar-model-pill');

  const STATE_STYLES = {
    RUNNING: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
    PAUSED: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
    STOPPED: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
    ERROR: 'bg-rose-600/25 text-rose-200 border-rose-500/60',
    IDLE: 'bg-slate-800 text-slate-200 border-white/[0.08]',
  };

  return {
    el,
    setConnection(connected) {
      wsPill.textContent = connected ? 'WS LIVE' : 'WS OFF';
      wsPill.className = connected
        ? 'px-1.5 py-0.5 rounded text-[10px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
        : 'px-1.5 py-0.5 rounded text-[10px] font-mono bg-rose-500/15 text-rose-300 border border-rose-500/30';
    },
    setActiveModel(label) {
      modelPill.textContent = label || 'local-bt';
    },
    updateTelemetry(t) {
      if (!t) return;
      const st = t.state || 'IDLE';
      statePill.textContent = st;
      statePill.className = `px-2 py-0.5 rounded font-mono text-[10.5px] font-semibold border ${STATE_STYLES[st] || STATE_STYLES.IDLE}`;

      if (t.sim_speed && Number(speedSelect.value) !== Number(t.sim_speed)) {
        speedSelect.value = String(t.sim_speed);
      }

      if (t.manifest?.robot_id) {
        manifestPill.textContent = t.manifest.robot_id;
      }

      const safety = t.safety_status || {};
      const estopActive = Boolean(safety.estop_active);
      clearEstopBtn.classList.toggle('hidden', !estopActive);
      estopBtn.classList.toggle('animate-pulse', estopActive);

      if (estopActive) {
        wdLed.className = 'w-2 h-2 rounded-full bg-rose-500 animate-ping';
        wdText.textContent = 'E-STOP';
        wdText.className = 'text-[10.5px] font-mono text-rose-300 font-semibold';
      } else {
        const age = safety.heartbeat_age_ms;
        wdLed.className = 'w-2 h-2 rounded-full bg-emerald-400';
        wdText.textContent = age !== null && age !== undefined ? `WD ${age}ms` : 'WD OK';
        wdText.className = 'text-[10.5px] font-mono text-slate-300';
      }
    },
  };
}
