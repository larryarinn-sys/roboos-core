/**
 * HardwareManager App — Robot Manifest Switcher, Layer 0 Safety Limits & Bundle Export
 */

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

export function mountHardwareManager(container, { client, onManifestChanged }) {
  container.innerHTML = `
    <div class="p-2.5 flex flex-col gap-2.5 h-full overflow-y-auto">
      <div class="flex items-center justify-between gap-2">
        <span class="text-[11px] font-mono uppercase text-slate-400">Robot Embodiment</span>
        <a id="hw-download-bundle" href="/api/export-bundle"
          class="px-2.5 py-1 rounded bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/35 text-[11px] font-mono text-cyan-300 transition-colors">
          Download .zip Bundle
        </a>
      </div>

      <div id="hw-manifest-cards" class="flex flex-col gap-1.5"></div>

      <div class="bg-[#080c11] border border-white/[0.07] rounded-md p-2.5">
        <div class="text-[10.5px] font-mono uppercase text-slate-400 mb-1.5">Layer 0 Safety Limits (Immutable)</div>
        <div id="hw-limits-grid" class="grid grid-cols-2 gap-x-3 gap-y-1 text-[10.5px] font-mono"></div>
      </div>

      <div class="bg-[#080c11] border border-white/[0.07] rounded-md p-2.5">
        <div class="text-[10.5px] font-mono uppercase text-slate-400 mb-1.5">Active Capabilities</div>
        <div id="hw-caps-list" class="flex flex-wrap gap-1"></div>
      </div>
    </div>
  `;

  const cardsEl = container.querySelector('#hw-manifest-cards');
  const limitsGrid = container.querySelector('#hw-limits-grid');
  const capsList = container.querySelector('#hw-caps-list');

  let manifests = [];
  let activeId = 'dustbin_bot';

  function renderDetails(manifest) {
    if (!manifest) return;
    const lim = manifest.safety_limits || {};
    const rows = [
      ['Max Linear', `${lim.max_linear_speed_mps ?? '-'} m/s`],
      ['Max Reverse', `${lim.max_reverse_speed_mps ?? '-'} m/s`],
      ['Max Turn/Tick', `${lim.max_turn_per_tick_deg ?? '-'} deg`],
      ['Min Obstacle', `${lim.min_obstacle_stop_m ?? '-'} m`],
      ['Watchdog', `${lim.watchdog_timeout_ms ?? '-'} ms`],
      ['Geofence', `${lim.geofence_margin_m ?? '-'} m`],
      ['Footprint R', `${manifest.kinematics?.footprint_radius_m ?? '-'} m`],
      ['Max Climb', `${manifest.kinematics?.max_climb_height_m ?? '-'} m`],
    ];
    limitsGrid.innerHTML = rows
      .map(([k, v]) => `<div class="text-slate-400">${escapeHtml(k)}:</div><div class="text-cyan-300 text-right">${escapeHtml(v)}</div>`)
      .join('');

    capsList.innerHTML = (manifest.capabilities || [])
      .map((c) => `<span class="px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/25 text-[10px] font-mono text-emerald-300">${escapeHtml(c)}</span>`)
      .join('');
  }

  function renderCards() {
    cardsEl.innerHTML = '';
    for (const m of manifests) {
      const isActive = m.id === activeId || m.robot_id === activeId;
      const card = document.createElement('button');
      card.type = 'button';
      card.className = `text-left p-2 rounded-md border transition-colors ${
        isActive
          ? 'bg-cyan-500/15 border-cyan-500/45'
          : 'bg-[#111822] hover:bg-[#172130] border-white/[0.08]'
      }`;
      card.innerHTML = `
        <div class="flex items-center justify-between gap-2">
          <span class="font-semibold text-[12px] text-slate-100">${escapeHtml(m.name)}</span>
          <span class="text-[10px] font-mono ${isActive ? 'text-cyan-300' : 'text-slate-400'}">${isActive ? 'ACTIVE' : escapeHtml(m.kinematics?.type || '')}</span>
        </div>
        <div class="text-[10.5px] text-slate-400 mt-0.5">${escapeHtml(m.description || '')}</div>
      `;
      card.addEventListener('click', async () => {
        const res = await client.selectManifest(m.id);
        if (res?.ok) {
          activeId = res.active_manifest_id;
          renderCards();
          renderDetails(res.manifest);
          if (onManifestChanged) onManifestChanged(res);
        }
      });
      cardsEl.appendChild(card);
    }
  }

  return {
    setManifests(list, activeManifestId, activeManifest) {
      manifests = list || [];
      activeId = activeManifestId || activeId;
      renderCards();
      const cur = activeManifest || manifests.find((x) => x.id === activeId);
      renderDetails(cur);
    },
    updateTelemetry(t) {
      if (t?.manifest && t.manifest.robot_id) {
        const found = manifests.find((m) => m.robot_id === t.manifest.robot_id);
        if (found && found.id !== activeId) {
          activeId = found.id;
          renderCards();
        }
        renderDetails(t.manifest);
      }
    },
  };
}
