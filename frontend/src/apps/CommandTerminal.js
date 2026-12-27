/**
 * CommandTerminal App — System 2 Natural Language Planner & Failure Healer
 */

export function mountCommandTerminal(container, { client, onPlanResult }) {
  container.innerHTML = `
    <div class="p-2.5 flex flex-col gap-2 overflow-y-auto h-full">
      <form id="cmd-form" class="flex flex-col gap-1.5">
        <div class="flex items-center gap-1.5">
          <div class="flex-1 flex items-center bg-[#080c11] border border-white/[0.1] focus-within:border-cyan-500/60 rounded-md px-2">
            <span class="text-cyan-400 font-mono text-xs mr-1.5 select-none">&gt;_</span>
            <input id="cmd-prompt-input" type="text"
              placeholder='Describe robot behavior (e.g. "Follow me at 1.5m, collect trash, dock < 20%")...'
              class="w-full bg-transparent py-1.5 text-[12px] text-slate-100 placeholder-slate-500 focus:outline-none" />
          </div>
          <select id="cmd-provider" class="bg-[#151c26] border border-white/[0.08] rounded-md px-2 py-1.5 text-[11px] font-mono text-slate-200 focus:outline-none">
            <option value="auto">Auto Router</option>
            <option value="local">Local BT Compiler</option>
            <option value="ollama">Ollama (Local)</option>
            <option value="gemini">Gemini</option>
            <option value="deepseek">DeepSeek</option>
            <option value="openai">OpenAI</option>
          </select>
        </div>

        <div class="flex items-center justify-between gap-1.5 flex-wrap">
          <div class="flex items-center gap-1 flex-wrap">
            <button type="button" data-mod="return to dock when battery < 25%" class="cmd-mod-chip px-1.5 py-0.5 rounded bg-[#141c26] hover:bg-[#1c2634] border border-white/[0.07] text-[10px] font-mono text-slate-400 hover:text-cyan-300">+ Auto-Dock</button>
            <button type="button" data-mod="red LED and alert on restricted zone" class="cmd-mod-chip px-1.5 py-0.5 rounded bg-[#141c26] hover:bg-[#1c2634] border border-white/[0.07] text-[10px] font-mono text-slate-400 hover:text-cyan-300">+ Red Alert</button>
            <button type="button" data-mod="at slow speed" class="cmd-mod-chip px-1.5 py-0.5 rounded bg-[#141c26] hover:bg-[#1c2634] border border-white/[0.07] text-[10px] font-mono text-slate-400 hover:text-cyan-300">+ Slow</button>
          </div>
          <div class="flex items-center gap-1.5">
            <button id="cmd-btn-heal" type="button" class="px-2.5 py-1 rounded bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/40 text-amber-300 font-semibold text-[11px] transition-colors">
              Heal Failure
            </button>
            <button id="cmd-btn-submit" type="submit" class="px-3 py-1 rounded bg-cyan-500 hover:bg-cyan-400 text-[#051017] font-semibold text-[11.5px] transition-colors">
              Compile BT
            </button>
          </div>
        </div>
      </form>

      <div id="cmd-capability-banner" class="hidden rounded-md bg-rose-950/70 border border-rose-500/45 px-2.5 py-2 text-[11px] text-rose-200">
        <div class="font-semibold text-rose-300 mb-0.5">Capability Rejected by Robot Manifest</div>
        <div id="cmd-capability-detail" class="font-mono text-[10.5px]"></div>
      </div>

      <div id="cmd-status-line" class="text-[11px] font-mono text-slate-400">Ready. Enter a plain-English goal or run Heal Failure after an obstacle stop.</div>
      <div id="cmd-traits" class="flex items-center gap-1 flex-wrap"></div>

      <div class="flex-1 min-h-[84px] flex flex-col bg-[#080c11] border border-white/[0.07] rounded-md overflow-hidden">
        <div class="px-2.5 py-1 bg-[#111822] border-b border-white/[0.06] flex items-center justify-between text-[10px] font-mono text-slate-400">
          <span>Behavior Tree Preview</span>
          <span id="cmd-bt-id" class="text-cyan-300">-</span>
        </div>
        <pre id="cmd-bt-preview" class="flex-1 p-2 text-[10.5px] font-mono text-slate-300 overflow-auto m-0"></pre>
      </div>
    </div>
  `;

  const form = container.querySelector('#cmd-form');
  const promptInput = container.querySelector('#cmd-prompt-input');
  const providerSel = container.querySelector('#cmd-provider');
  const submitBtn = container.querySelector('#cmd-btn-submit');
  const healBtn = container.querySelector('#cmd-btn-heal');
  const capBanner = container.querySelector('#cmd-capability-banner');
  const capDetail = container.querySelector('#cmd-capability-detail');
  const statusLine = container.querySelector('#cmd-status-line');
  const traitsEl = container.querySelector('#cmd-traits');
  const btIdEl = container.querySelector('#cmd-bt-id');
  const btPreview = container.querySelector('#cmd-bt-preview');

  container.querySelectorAll('.cmd-mod-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const mod = btn.dataset.mod || '';
      const cur = promptInput.value.trim();
      if (!cur) promptInput.value = mod;
      else if (!cur.toLowerCase().includes(mod.toLowerCase())) {
        promptInput.value = `${cur}, ${mod}`;
      }
      promptInput.focus();
    });
  });

  function renderResult(res) {
    if (!res) return;
    const rejected = res.accepted === false || (Array.isArray(res.missing_capabilities) && res.missing_capabilities.length > 0);
    if (rejected) {
      capBanner.classList.remove('hidden');
      const caps = (res.missing_capabilities || []).join(', ');
      capDetail.textContent = `${res.reason || res.error || 'Unsupported capability'}${caps ? ` | Missing: [${caps}]` : ''}`;
    } else {
      capBanner.classList.add('hidden');
    }

    statusLine.textContent = res.note || res.reason || res.diagnosis || 'Compiled.';
    traitsEl.innerHTML = '';
    for (const t of (res.traits || []).slice(0, 6)) {
      const span = document.createElement('span');
      span.className = 'px-1.5 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/20 text-[10px] font-mono text-cyan-300';
      span.textContent = t;
      traitsEl.appendChild(span);
    }

    if (res.behavior_tree) {
      btIdEl.textContent = `${res.behavior_tree.id || 'bt'} (${res.provider || 'local'})`;
      btPreview.textContent = JSON.stringify(res.behavior_tree, null, 2);
    }
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const text = promptInput.value.trim();
    if (!text) return;
    submitBtn.disabled = true;
    submitBtn.textContent = 'Compiling...';
    try {
      const res = await client.generate(text, providerSel.value);
      renderResult(res);
      if (onPlanResult) onPlanResult(res);
    } catch (err) {
      statusLine.textContent = `Planner error: ${err.message}`;
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Compile BT';
    }
  });

  healBtn.addEventListener('click', async () => {
    healBtn.disabled = true;
    healBtn.textContent = 'Healing...';
    try {
      const res = await client.healFailure({ provider: providerSel.value, apply_to_sim: true });
      renderResult({
        accepted: res.valid,
        behavior_tree: res.patched_bt,
        provider: res.provider,
        note: `Self-Heal: ${res.diagnosis}`,
        traits: ['Self-Healed BT', `${res.window_frames || 0} frames replayed`],
      });
      if (onPlanResult) onPlanResult(res);
    } catch (err) {
      statusLine.textContent = `Heal error: ${err.message}`;
    } finally {
      healBtn.disabled = false;
      healBtn.textContent = 'Heal Failure';
    }
  });

  return {
    setPrompt(text) {
      promptInput.value = text || '';
    },
    setBehaviorTree(bt) {
      if (bt) {
        btIdEl.textContent = bt.id || 'active-bt';
        btPreview.textContent = JSON.stringify(bt, null, 2);
      }
    },
    setProvider(prov) {
      if (prov) providerSel.value = prov;
    },
  };
}
