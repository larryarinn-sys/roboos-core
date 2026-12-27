/**
 * InspectorApp — Live Behavior Tree Node Highlighter, Code Editor, HAL Trace & Radar
 */

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

export function mountInspectorApp(container, { client }) {
  container.innerHTML = `
    <div class="flex flex-col h-full min-h-0">
      <div class="bg-[#111822] border-b border-white/[0.07] px-2.5 py-1.5 flex items-center justify-between gap-2 shrink-0">
        <div class="flex items-center gap-1 text-[11px] font-mono">
          <button data-tab="bt" class="ins-tab px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300">BT Live</button>
          <button data-tab="code" class="ins-tab px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">Code</button>
          <button data-tab="trace" class="ins-tab px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">HAL / Logs</button>
          <button data-tab="radar" class="ins-tab px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">Radar</button>
        </div>
        <span id="ins-policy-name" class="text-[10px] font-mono text-slate-400 truncate">-</span>
      </div>

      <!-- Tab 1: Live Behavior Tree -->
      <div id="ins-pane-bt" class="ins-pane flex-1 min-h-0 overflow-y-auto p-2.5 flex flex-col gap-1.5">
        <div class="text-[11px] font-mono text-slate-500">Compile a Behavior Tree or run a skill to inspect live node ticks.</div>
      </div>

      <!-- Tab 2: Python Script Editor -->
      <div id="ins-pane-code" class="ins-pane hidden flex-1 min-h-0 flex flex-col">
        <div class="bg-[#0e141d] border-b border-white/[0.06] px-2.5 py-1 flex items-center justify-between gap-1.5 shrink-0">
          <span id="ins-sandbox-pill" class="px-1.5 py-0.5 rounded text-[10px] font-mono bg-emerald-500/10 text-emerald-300 border border-emerald-500/25">AST Sandbox OK</span>
          <div class="flex items-center gap-1">
            <button id="ins-btn-load" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] font-mono text-cyan-300">Load</button>
            <button id="ins-btn-explain" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] font-mono text-slate-200">Explain</button>
            <button id="ins-btn-export" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] font-mono text-slate-200">Export .py</button>
          </div>
        </div>
        <div id="ins-explain-box" class="hidden bg-[#101c26] border-b border-cyan-500/25 px-2.5 py-1.5 text-[10.5px] text-slate-200"></div>
        <textarea id="ins-code-textarea" spellcheck="false" class="flex-1 w-full bg-[#0a0f15] text-slate-200 font-mono text-[11.5px] p-2.5 resize-none focus:outline-none leading-relaxed"></textarea>
        <div id="ins-code-err" class="hidden bg-rose-950/75 border-t border-rose-500/40 px-2.5 py-1.5 text-[10.5px] font-mono text-rose-200"></div>
      </div>

      <!-- Tab 3: HAL Trace & System Logs -->
      <div id="ins-pane-trace" class="ins-pane hidden flex-1 min-h-0 flex flex-col p-2.5 gap-2 overflow-y-auto">
        <div>
          <div class="text-[10px] font-mono uppercase text-slate-500 mb-1">Active HAL Trace</div>
          <div id="ins-hal-list" class="flex flex-wrap gap-1 font-mono text-[10px]"></div>
        </div>
        <div>
          <div class="text-[10px] font-mono uppercase text-slate-500 mb-1">Layer 0 Safety Interventions</div>
          <div id="ins-safety-list" class="font-mono text-[10.5px] text-amber-300 space-y-0.5"></div>
        </div>
        <div class="flex-1 min-h-[100px] flex flex-col">
          <div class="text-[10px] font-mono uppercase text-slate-500 mb-1">Kernel Console</div>
          <div id="ins-log-list" class="flex-1 bg-[#080c11] border border-white/[0.06] rounded p-2 font-mono text-[10.5px] overflow-y-auto space-y-0.5"></div>
        </div>
      </div>

      <!-- Tab 4: Polar LiDAR Radar -->
      <div id="ins-pane-radar" class="ins-pane hidden flex-1 min-h-0 flex flex-col items-center justify-center p-2.5 gap-2">
        <canvas id="ins-radar-canvas" width="220" height="220" class="rounded-full bg-[#080c11] border border-white/[0.08]"></canvas>
        <div id="ins-radar-readout" class="text-[10.5px] font-mono text-slate-300 text-center">Front: - | Left: - | Right: - | Rear: -</div>
      </div>
    </div>
  `;

  let activeTab = 'bt';
  let activeBt = null;
  const btPane = container.querySelector('#ins-pane-bt');
  const codeTextarea = container.querySelector('#ins-code-textarea');
  const codeErr = container.querySelector('#ins-code-err');
  const sandboxPill = container.querySelector('#ins-sandbox-pill');
  const explainBox = container.querySelector('#ins-explain-box');
  const policyNameEl = container.querySelector('#ins-policy-name');
  const halList = container.querySelector('#ins-hal-list');
  const safetyList = container.querySelector('#ins-safety-list');
  const logList = container.querySelector('#ins-log-list');
  const radarCanvas = container.querySelector('#ins-radar-canvas');
  const radarReadout = container.querySelector('#ins-radar-readout');

  const panes = {
    bt: container.querySelector('#ins-pane-bt'),
    code: container.querySelector('#ins-pane-code'),
    trace: container.querySelector('#ins-pane-trace'),
    radar: container.querySelector('#ins-pane-radar'),
  };

  container.querySelectorAll('.ins-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      activeTab = btn.dataset.tab;
      container.querySelectorAll('.ins-tab').forEach((b) => {
        b.className = b === btn
          ? 'ins-tab px-2 py-0.5 rounded bg-cyan-500/20 text-cyan-300'
          : 'ins-tab px-2 py-0.5 rounded text-slate-400 hover:text-slate-200';
      });
      for (const [k, p] of Object.entries(panes)) {
        p.classList.toggle('hidden', k !== activeTab);
      }
    });
  });

  function renderBtNode(node, statuses, depth = 0) {
    if (!node) return '';
    const st = statuses?.[node.id] || '';
    const cls = st ? `bt-status-${st}` : '';
    const label = node.condition || node.action || node.name || node.id;
    const badgeColor =
      st === 'RUNNING'
        ? 'text-cyan-300'
        : st === 'SUCCESS'
          ? 'text-emerald-300'
          : st === 'FAILURE'
            ? 'text-rose-300'
            : 'text-slate-500';
    const childrenHtml = (node.children || [])
      .map((ch) => renderBtNode(ch, statuses, depth + 1))
      .join('');

    return `
      <div style="margin-left: ${depth * 12}px" class="mb-1">
        <div class="bt-node-card ${cls} flex items-center justify-between gap-2">
          <div class="truncate">
            <span class="text-slate-400">[${escapeHtml(node.type)}]</span>
            <span class="text-slate-100 font-semibold">${escapeHtml(label)}</span>
          </div>
          <span class="text-[9.5px] font-semibold ${badgeColor} shrink-0">${escapeHtml(st || 'IDLE')}</span>
        </div>
        ${childrenHtml}
      </div>
    `;
  }

  function drawRadar(rays) {
    const ctx = radarCanvas.getContext('2d');
    const w = radarCanvas.width;
    const h = radarCanvas.height;
    const cx = w / 2;
    const cy = h / 2;
    const maxR = Math.min(cx, cy) - 12;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = '#080c11';
    ctx.fillRect(0, 0, w, h);

    ctx.strokeStyle = 'rgba(148, 163, 184, 0.14)';
    for (const frac of [0.33, 0.66, 1.0]) {
      ctx.beginPath();
      ctx.arc(cx, cy, maxR * frac, 0, Math.PI * 2);
      ctx.stroke();
    }

    if (!rays?.length) return;
    ctx.beginPath();
    rays.forEach((r, idx) => {
      const ang = ((r.angle - 90) * Math.PI) / 180;
      const distNorm = Math.min(1.0, (r.distance || 5.5) / 5.5);
      const px = cx + Math.cos(ang) * distNorm * maxR;
      const py = cy + Math.sin(ang) * distNorm * maxR;
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  container.querySelector('#ins-btn-load').addEventListener('click', async () => {
    const res = await client.loadCode(codeTextarea.value);
    if (res.valid) {
      sandboxPill.textContent = 'AST Sandbox OK';
      sandboxPill.className = 'px-1.5 py-0.5 rounded text-[10px] font-mono bg-emerald-500/10 text-emerald-300 border border-emerald-500/25';
      codeErr.classList.add('hidden');
    } else {
      sandboxPill.textContent = res.line ? `Line ${res.line} Blocked` : 'Sandbox Blocked';
      sandboxPill.className = 'px-1.5 py-0.5 rounded text-[10px] font-mono bg-rose-500/15 text-rose-300 border border-rose-500/35';
      codeErr.textContent = res.error || 'Validation error';
      codeErr.classList.remove('hidden');
    }
  });

  container.querySelector('#ins-btn-explain').addEventListener('click', async () => {
    const res = await client.explainCode(codeTextarea.value);
    explainBox.classList.remove('hidden');
    explainBox.innerHTML = `<div class="font-semibold text-cyan-300 mb-0.5">${escapeHtml(res.summary || '')}</div>` +
      (res.bullets || []).map((b) => `<div>• ${escapeHtml(b)}</div>`).join('');
  });

  container.querySelector('#ins-btn-export').addEventListener('click', () => {
    const blob = new Blob([codeTextarea.value], { type: 'text/x-python' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'roboos_control_loop.py';
    a.click();
    URL.revokeObjectURL(url);
  });

  return {
    setCode(code) {
      if (typeof code === 'string') codeTextarea.value = code;
    },
    getCode() {
      return codeTextarea.value;
    },
    setBehaviorTree(bt) {
      activeBt = bt;
      if (bt?.root) {
        btPane.innerHTML = renderBtNode(bt.root, {});
      }
    },
    updateTelemetry(t) {
      if (!t) return;
      const trace = t.bt_trace || {};
      policyNameEl.textContent = trace.policy_name || t.active_mode || '-';

      if (activeBt?.root && activeTab === 'bt') {
        btPane.innerHTML = renderBtNode(activeBt.root, trace.node_statuses || {});
      }

      if (activeTab === 'trace') {
        halList.innerHTML = (t.trace || []).map((c) =>
          `<span class="px-1.5 py-0.5 rounded bg-[#141c27] border border-white/[0.07] text-cyan-300">${escapeHtml(c)}</span>`
        ).join('') || '<span class="text-slate-500">No HAL calls yet.</span>';

        const ints = t.safety_status?.last_interventions || [];
        safetyList.innerHTML = ints.length
          ? ints.map((i) => `<div>[${escapeHtml(i.code)}] ${escapeHtml(i.detail)}</div>`).join('')
          : '<div class="text-slate-500">No recent interventions.</div>';

        logList.innerHTML = (t.logs || []).slice(-24).map((l) =>
          `<div><span class="text-slate-500">[${escapeHtml(l.ts)}]</span> <span class="text-cyan-300">${escapeHtml(l.level)}</span> ${escapeHtml(l.message)}</div>`
        ).join('');
        logList.scrollTop = logList.scrollHeight;
      }

      if (activeTab === 'radar' && t.sensors) {
        const s = t.sensors;
        drawRadar((s.rays || []).map((r) => ({ angle: r.offset, distance: r.distance })));
        radarReadout.textContent = `F: ${s.distance_front}m | L: ${s.distance_left}m | R: ${s.distance_right}m | B: ${s.distance_rear}m`;
      }
    },
  };
}
