/**
 * SkillStoreApp — .roboskill Package Browser, Permission Prompt Modal & 5-Room Sim-Eval Dashboard
 */

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

export function mountSkillStoreApp(container, { client, onSkillActivated }) {
  container.innerHTML = `
    <div class="p-2.5 flex flex-col gap-2.5 h-full overflow-y-auto relative">
      <div class="flex items-center justify-between gap-2 flex-wrap">
        <div class="flex items-center gap-1.5">
          <span class="text-[11px] font-mono uppercase text-slate-400">Installed .roboskill</span>
          <span id="sk-ep-count" class="px-1.5 py-0.5 rounded bg-[#141c27] border border-white/[0.07] text-[10px] font-mono text-slate-400">0 episodes</span>
        </div>
        <div class="flex items-center gap-1.5">
          <label class="px-2 py-1 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] font-mono text-slate-200 cursor-pointer">
            Import .roboskill
            <input id="sk-import-input" type="file" accept=".roboskill,.zip" class="hidden" />
          </label>
          <button id="sk-btn-eval-active" type="button" class="px-2.5 py-1 rounded bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-500/40 text-[10.5px] font-semibold text-emerald-300">
            Run 5-Room Sim-Eval
          </button>
        </div>
      </div>

      <!-- 5-Room Sim-Eval Results Card -->
      <div id="sk-eval-card" class="hidden bg-[#080c11] border border-white/[0.08] rounded-md p-2.5 flex flex-col gap-1.5">
        <div class="flex items-center justify-between gap-2">
          <span id="sk-eval-title" class="text-[11px] font-mono font-semibold text-slate-200">5-Room Sim-Eval</span>
          <span id="sk-eval-badge" class="px-2 py-0.5 rounded text-[10px] font-mono font-bold border">PENDING</span>
        </div>
        <div id="sk-eval-metrics" class="text-[10.5px] font-mono text-slate-300"></div>
        <div id="sk-eval-rooms" class="space-y-1 text-[10px] font-mono"></div>
      </div>

      <div id="sk-list" class="flex flex-col gap-1.5"></div>

      <!-- Interactive Permission Prompt Modal -->
      <div id="sk-perm-modal" class="hidden fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
        <div class="bg-[#0f151d] border border-cyan-500/40 rounded-lg max-w-sm w-full p-4 shadow-2xl flex flex-col gap-3">
          <div class="text-[13px] font-semibold text-white">Skill Permission Request</div>
          <div id="sk-perm-desc" class="text-[11.5px] text-slate-300"></div>
          <div id="sk-perm-badges" class="flex flex-wrap gap-1.5"></div>
          <div class="flex items-center justify-end gap-2 mt-1">
            <button id="sk-perm-cancel" type="button" class="px-3 py-1 rounded bg-[#18212d] hover:bg-[#222d3d] text-[11px] text-slate-300 border border-white/[0.08]">Cancel</button>
            <button id="sk-perm-grant" type="button" class="px-3 py-1 rounded bg-cyan-500 hover:bg-cyan-400 text-[#051017] font-semibold text-[11px]">Grant &amp; Run</button>
          </div>
        </div>
      </div>
    </div>
  `;

  const listEl = container.querySelector('#sk-list');
  const epCountEl = container.querySelector('#sk-ep-count');
  const evalCard = container.querySelector('#sk-eval-card');
  const evalTitle = container.querySelector('#sk-eval-title');
  const evalBadge = container.querySelector('#sk-eval-badge');
  const evalMetrics = container.querySelector('#sk-eval-metrics');
  const evalRooms = container.querySelector('#sk-eval-rooms');
  const evalActiveBtn = container.querySelector('#sk-btn-eval-active');
  const importInput = container.querySelector('#sk-import-input');

  const permModal = container.querySelector('#sk-perm-modal');
  const permDesc = container.querySelector('#sk-perm-desc');
  const permBadges = container.querySelector('#sk-perm-badges');
  const permCancel = container.querySelector('#sk-perm-cancel');
  const permGrant = container.querySelector('#sk-perm-grant');

  let skills = [];
  let pendingPermSkill = null;

  async function refreshEpisodes() {
    try {
      const res = await client.getEpisodes(20);
      const count = (res?.episodes || []).length;
      epCountEl.textContent = `${count} episode${count === 1 ? '' : 's'}`;
    } catch {
      // ignore offline
    }
  }

  function openPermissionModal(skill, missingPerms) {
    pendingPermSkill = { skill, missingPerms };
    permDesc.textContent = `"${skill.name}" (v${skill.version}) requests access to the following robot capabilities before execution:`;
    permBadges.innerHTML = (missingPerms || skill.permissions || [])
      .map((p) => `<span class="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/35 text-[10.5px] font-mono text-amber-200">${escapeHtml(p)}</span>`)
      .join('');
    permModal.classList.remove('hidden');
  }

  permCancel.addEventListener('click', () => {
    pendingPermSkill = null;
    permModal.classList.add('hidden');
  });

  permGrant.addEventListener('click', async () => {
    if (!pendingPermSkill) return;
    const { skill } = pendingPermSkill;
    permModal.classList.add('hidden');
    pendingPermSkill = null;
    const runRes = await client.runSkill(skill.id, true);
    await refreshSkills();
    if (runRes?.ok && onSkillActivated) onSkillActivated(skill, runRes);
  });

  function renderEvalSummary(summary) {
    if (!summary) return;
    evalCard.classList.remove('hidden');
    evalTitle.textContent = `5-Room Sim-Eval: ${summary.skill_id}`;
    const pct = Math.round((summary.success_rate || 0) * 100);
    const ready = Boolean(summary.hardware_ready);
    evalBadge.textContent = ready ? 'HARDWARE READY' : 'NEEDS TUNING';
    evalBadge.className = ready
      ? 'px-2 py-0.5 rounded text-[10px] font-mono font-bold border bg-emerald-500/20 text-emerald-300 border-emerald-500/45'
      : 'px-2 py-0.5 rounded text-[10px] font-mono font-bold border bg-amber-500/20 text-amber-300 border-amber-500/45';

    evalMetrics.textContent = `Success: ${pct}% (${summary.rooms_tested} rooms) | Safety Violations: ${summary.total_safety_violations} | Avg Time: ${summary.avg_time_to_goal_s}s`;
    evalRooms.innerHTML = (summary.scenario_results || [])
      .map((r) => `
        <div class="flex items-center justify-between px-2 py-1 rounded bg-[#0f1620] border border-white/[0.05]">
          <span class="text-slate-300 truncate">${escapeHtml(r.room_name || r.room_id)}</span>
          <span class="${r.success ? 'text-emerald-300' : 'text-rose-300'}">${r.success ? 'PASS' : 'FAIL'} (${r.time_to_goal_s}s, viol:${r.safety_violations})</span>
        </div>
      `)
      .join('');
    refreshEpisodes();
  }

  async function runEval(skillId = null) {
    evalActiveBtn.disabled = true;
    evalActiveBtn.textContent = 'Running Eval...';
    try {
      const summary = await client.runSimEval(skillId, 5, 42);
      renderEvalSummary(summary);
    } finally {
      evalActiveBtn.disabled = false;
      evalActiveBtn.textContent = 'Run 5-Room Sim-Eval';
    }
  }

  evalActiveBtn.addEventListener('click', () => runEval(skills[0]?.id || 'portable-dustbin'));

  importInput.addEventListener('change', async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      await client.installSkillFile(file, true);
      await refreshSkills();
    } catch (err) {
      console.error('Install failed:', err);
    } finally {
      importInput.value = '';
    }
  });

  function renderSkills() {
    listEl.innerHTML = '';
    for (const sk of skills) {
      const card = document.createElement('div');
      card.className = 'p-2 rounded-md bg-[#111822] border border-white/[0.08] flex flex-col gap-1.5';
      const compatBadge = sk.compatible
        ? '<span class="px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-300 border border-emerald-500/25 text-[9.5px] font-mono">COMPATIBLE</span>'
        : `<span class="px-1.5 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/35 text-[9.5px] font-mono">NEEDS: ${escapeHtml((sk.missing_capabilities || []).join(', '))}</span>`;

      card.innerHTML = `
        <div class="flex items-center justify-between gap-2">
          <div class="min-w-0">
            <span class="font-semibold text-[12px] text-slate-100">${escapeHtml(sk.name)}</span>
            <span class="text-[10px] font-mono text-slate-500 ml-1">v${escapeHtml(sk.version)}</span>
          </div>
          ${compatBadge}
        </div>
        <div class="text-[10.5px] text-slate-400">${escapeHtml(sk.description)}</div>
        <div class="flex items-center justify-between gap-1.5 flex-wrap pt-0.5">
          <div class="flex items-center gap-1 flex-wrap">
            ${(sk.permissions || []).map((p) => {
              const granted = (sk.granted_permissions || []).includes(p);
              return `<span class="px-1.5 py-0.5 rounded text-[9.5px] font-mono border ${granted ? 'bg-cyan-500/10 text-cyan-300 border-cyan-500/25' : 'bg-amber-500/10 text-amber-300 border-amber-500/25'}">${escapeHtml(p)}</span>`;
            }).join('')}
          </div>
          <div class="flex items-center gap-1">
            <button type="button" class="sk-btn-eval px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10px] font-mono text-emerald-300">Eval</button>
            <a href="/api/skills/${encodeURIComponent(sk.id)}/export" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10px] font-mono text-slate-300">Export</a>
            <button type="button" class="sk-btn-run px-2.5 py-0.5 rounded bg-cyan-500 hover:bg-cyan-400 disabled:bg-slate-700 disabled:text-slate-400 text-[#051017] font-semibold text-[10.5px]" ${sk.compatible ? '' : 'disabled'}>Run</button>
          </div>
        </div>
      `;

      card.querySelector('.sk-btn-eval').addEventListener('click', () => runEval(sk.id));
      card.querySelector('.sk-btn-run').addEventListener('click', async () => {
        const res = await client.runSkill(sk.id, false);
        if (res.status === 403 || res.status === 'permissions_required') {
          openPermissionModal(sk, res.missing_permissions || sk.permissions);
        } else if (res.ok) {
          await refreshSkills();
          if (onSkillActivated) onSkillActivated(sk, res);
        }
      });

      listEl.appendChild(card);
    }
  }

  async function refreshSkills() {
    try {
      const data = await client.getSkills();
      skills = data.skills || [];
      renderSkills();
      refreshEpisodes();
    } catch {
      // ignore offline
    }
  }

  return {
    refreshSkills,
    setSkills(list) {
      skills = list || [];
      renderSkills();
      refreshEpisodes();
    },
  };
}
