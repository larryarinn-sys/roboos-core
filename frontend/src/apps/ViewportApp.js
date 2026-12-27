/**
 * ViewportApp — High-FPS 2D Simulation Canvas, LiDAR Fan, A* Path, Safety Halo & Teleop Joystick
 */

const LED_HEX = {
  cyan: '#22d3ee',
  green: '#10b981',
  amber: '#f59e0b',
  red: '#f43f5e',
  blue: '#38bdf8',
  white: '#f8fafc',
};

export function mountViewportApp(container, { client }) {
  container.innerHTML = `
    <div class="flex flex-col h-full min-h-0">
      <div class="bg-[#111822] border-b border-white/[0.07] px-2.5 py-1.5 flex items-center justify-between gap-2 flex-wrap shrink-0">
        <div class="flex items-center gap-1.5 flex-wrap">
          <div class="flex items-center bg-[#080c11] border border-white/[0.08] rounded p-0.5 text-[10.5px]">
            <button data-tool="user" class="vp-tool px-2 py-0.5 rounded bg-sky-500/20 text-sky-300 font-medium">User</button>
            <button data-tool="trash" class="vp-tool px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">Trash</button>
            <button data-tool="obstacle" class="vp-tool px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">Obstacle</button>
            <button data-tool="robot" class="vp-tool px-2 py-0.5 rounded text-slate-400 hover:text-slate-200">Robot</button>
          </div>
          <select id="vp-map-select" class="bg-[#151c26] border border-white/[0.08] rounded px-2 py-0.5 text-[11px] font-medium text-slate-200 focus:outline-none"></select>
          <button id="vp-toggle-lidar" class="px-1.5 py-0.5 rounded text-[10px] font-mono border bg-cyan-500/10 border-cyan-500/30 text-cyan-300">LiDAR</button>
          <button id="vp-toggle-path" class="px-1.5 py-0.5 rounded text-[10px] font-mono border bg-cyan-500/10 border-cyan-500/30 text-cyan-300">A*</button>
          <button id="vp-toggle-halo" class="px-1.5 py-0.5 rounded text-[10px] font-mono border bg-cyan-500/10 border-cyan-500/30 text-cyan-300">Halo</button>
        </div>

        <div class="flex items-center gap-1 flex-wrap">
          <button id="vp-spawn-trash" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] text-orange-300">+ Trash</button>
          <button id="vp-empty-bin" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] text-slate-300">Empty Bin</button>
          <button id="vp-low-bat" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] text-amber-300">Low Bat</button>
          <button id="vp-recharge" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] text-emerald-300">Recharge</button>
          <button id="vp-clear-obs" class="px-2 py-0.5 rounded bg-[#18212d] hover:bg-[#222d3d] border border-white/[0.08] text-[10.5px] text-slate-300">Clear Obs</button>
        </div>
      </div>

      <div id="vp-canvas-wrap" class="relative flex-1 min-h-[220px] bg-[#090d13] overflow-hidden">
        <canvas id="vp-canvas" class="w-full h-full block cursor-crosshair"></canvas>

        <!-- On-Screen Joystick / Teleop Override Pad -->
        <div class="absolute bottom-2.5 right-2.5 bg-[#0f151d]/90 border border-white/[0.1] rounded-lg p-2 backdrop-blur-sm flex flex-col items-center gap-1 shadow-lg">
          <div class="flex items-center gap-1.5 w-full justify-between mb-0.5">
            <span class="text-[9.5px] font-mono text-cyan-300 uppercase">Teleop (HITL)</span>
            <button id="vp-wasd-btn" type="button" class="px-1.5 py-0.2 rounded text-[9px] font-mono border border-white/[0.1] bg-[#161f2b] text-slate-300">WASD: OFF</button>
          </div>
          <button id="vp-joy-up" type="button" class="w-7 h-6 rounded bg-[#182230] hover:bg-cyan-500/25 border border-white/[0.1] text-[11px] font-mono text-slate-200">&#9650;</button>
          <div class="flex items-center gap-1">
            <button id="vp-joy-left" type="button" class="w-7 h-6 rounded bg-[#182230] hover:bg-cyan-500/25 border border-white/[0.1] text-[11px] font-mono text-slate-200">&#9664;</button>
            <button id="vp-joy-stop" type="button" class="w-7 h-6 rounded bg-rose-500/20 hover:bg-rose-500/35 border border-rose-500/35 text-[9px] font-mono text-rose-200">STOP</button>
            <button id="vp-joy-right" type="button" class="w-7 h-6 rounded bg-[#182230] hover:bg-cyan-500/25 border border-white/[0.1] text-[11px] font-mono text-slate-200">&#9654;</button>
          </div>
          <button id="vp-joy-down" type="button" class="w-7 h-6 rounded bg-[#182230] hover:bg-cyan-500/25 border border-white/[0.1] text-[11px] font-mono text-slate-200">&#9660;</button>
        </div>
      </div>

      <div class="h-8 bg-[#111822] border-t border-white/[0.07] px-3 flex items-center justify-between text-[10.5px] font-mono text-slate-300 shrink-0 overflow-x-auto gap-3">
        <span id="vp-stat-pose">Pose: (0.0, 0.0) 0°</span>
        <span id="vp-stat-vel">Vel: 0.00 m/s</span>
        <span id="vp-stat-bat">Bat: 100%</span>
        <span id="vp-stat-bin">Bin: 0%</span>
        <span id="vp-stat-tick">Tick: 0 (0.0 ms)</span>
      </div>
    </div>
  `;

  const canvasWrap = container.querySelector('#vp-canvas-wrap');
  const canvas = container.querySelector('#vp-canvas');
  const mapSelect = container.querySelector('#vp-map-select');
  const wasdBtn = container.querySelector('#vp-wasd-btn');

  let telemetry = null;
  let toolMode = 'user';
  let dragging = null;
  let showLidar = true;
  let showPath = true;
  let showHalo = true;
  let wasdEnabled = false;

  container.querySelectorAll('.vp-tool').forEach((btn) => {
    btn.addEventListener('click', () => {
      toolMode = btn.dataset.tool;
      container.querySelectorAll('.vp-tool').forEach((b) => {
        b.className = b === btn
          ? 'vp-tool px-2 py-0.5 rounded bg-sky-500/20 text-sky-300 font-medium'
          : 'vp-tool px-2 py-0.5 rounded text-slate-400 hover:text-slate-200';
      });
    });
  });

  function toggleChip(btn, stateSetter, getter) {
    btn.addEventListener('click', () => {
      const next = !getter();
      stateSetter(next);
      btn.className = next
        ? 'px-1.5 py-0.5 rounded text-[10px] font-mono border bg-cyan-500/10 border-cyan-500/30 text-cyan-300'
        : 'px-1.5 py-0.5 rounded text-[10px] font-mono border border-white/[0.06] text-slate-500';
      draw();
    });
  }

  toggleChip(container.querySelector('#vp-toggle-lidar'), (v) => { showLidar = v; }, () => showLidar);
  toggleChip(container.querySelector('#vp-toggle-path'), (v) => { showPath = v; }, () => showPath);
  toggleChip(container.querySelector('#vp-toggle-halo'), (v) => { showHalo = v; }, () => showHalo);

  mapSelect.addEventListener('change', (e) => client.switchMap(e.target.value));
  container.querySelector('#vp-spawn-trash').addEventListener('click', () => client.control('spawn_trash'));
  container.querySelector('#vp-empty-bin').addEventListener('click', () => client.control('empty_bin'));
  container.querySelector('#vp-low-bat').addEventListener('click', () => client.control('drain_battery'));
  container.querySelector('#vp-recharge').addEventListener('click', () => client.control('recharge'));
  container.querySelector('#vp-clear-obs').addEventListener('click', () => client.control('clear_obstacles'));

  function setWasd(active) {
    wasdEnabled = Boolean(active);
    wasdBtn.textContent = wasdEnabled ? 'WASD: ON' : 'WASD: OFF';
    wasdBtn.className = wasdEnabled
      ? 'px-1.5 py-0.2 rounded text-[9px] font-mono border border-cyan-400/60 bg-cyan-500/20 text-cyan-200'
      : 'px-1.5 py-0.2 rounded text-[9px] font-mono border border-white/[0.1] bg-[#161f2b] text-slate-300';
  }

  wasdBtn.addEventListener('click', () => setWasd(!wasdEnabled));
  container.querySelector('#vp-joy-up').addEventListener('click', () => client.sendTeleop(0.85, 0));
  container.querySelector('#vp-joy-down').addEventListener('click', () => client.sendTeleop(-0.6, 0));
  container.querySelector('#vp-joy-left').addEventListener('click', () => client.sendTeleop(0.25, -20));
  container.querySelector('#vp-joy-right').addEventListener('click', () => client.sendTeleop(0.25, 20));
  container.querySelector('#vp-joy-stop').addEventListener('click', () => client.sendTeleop(0.0, 0.0));

  function screenToWorld(clientX, clientY) {
    if (!telemetry?.room) return null;
    const rect = canvas.getBoundingClientRect();
    const px = clientX - rect.left;
    const py = clientY - rect.top;
    const pad = 24;
    const rw = telemetry.room.width;
    const rh = telemetry.room.height;
    const scale = Math.min((rect.width - pad * 2) / rw, (rect.height - pad * 2) / rh);
    const ox = (rect.width - rw * scale) / 2;
    const oy = (rect.height - rh * scale) / 2;
    return {
      wx: Math.max(0.25, Math.min(rw - 0.25, (px - ox) / scale)),
      wy: Math.max(0.25, Math.min(rh - 0.25, (py - oy) / scale)),
    };
  }

  canvas.addEventListener('pointerdown', (e) => {
    const pos = screenToWorld(e.clientX, e.clientY);
    if (!pos || !telemetry) return;

    const u = telemetry.entities?.user;
    const r = telemetry.robot;
    const nearUser = u && Math.hypot(pos.wx - u.x, pos.wy - u.y) < 0.55;
    const nearRobot = r && Math.hypot(pos.wx - r.x, pos.wy - r.y) < 0.45;

    if (toolMode === 'obstacle') {
      const hitObs = (telemetry.room?.obstacles || []).find(
        (o) => pos.wx >= o.x && pos.wx <= o.x + o.width && pos.wy >= o.y && pos.wy <= o.y + o.height
      );
      if (hitObs) client.removeObstacle(pos.wx, pos.wy);
      else client.addObstacle(pos.wx, pos.wy);
      return;
    }

    if (toolMode === 'robot' || (toolMode === 'user' && nearRobot && !nearUser)) {
      dragging = 'robot';
      client.moveRobot(pos.wx, pos.wy);
    } else if (toolMode === 'user' || nearUser) {
      dragging = 'user';
      client.moveUser(pos.wx, pos.wy);
    } else if (toolMode === 'trash') {
      client.addTrash(pos.wx, pos.wy);
    }
  });

  canvas.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const pos = screenToWorld(e.clientX, e.clientY);
    if (!pos) return;
    if (dragging === 'user') client.moveUser(pos.wx, pos.wy);
    if (dragging === 'robot') client.moveRobot(pos.wx, pos.wy);
  });

  window.addEventListener('pointerup', () => { dragging = null; });

  function draw() {
    if (!telemetry?.room) return;
    const dpr = window.devicePixelRatio || 1;
    const width = canvasWrap.clientWidth;
    const height = canvasWrap.clientHeight;
    if (width <= 0 || height <= 0) return;

    if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
    }

    const ctx = canvas.getContext('2d');
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.fillStyle = '#090d13';
    ctx.fillRect(0, 0, width, height);

    const { room, robot, sensors, entities, safety_status: safety } = telemetry;
    const pad = 24;
    const scale = Math.min((width - pad * 2) / room.width, (height - pad * 2) / room.height);
    const ox = (width - room.width * scale) / 2;
    const oy = (height - room.height * scale) / 2;
    const w2s = (wx, wy) => ({ sx: ox + wx * scale, sy: oy + wy * scale });

    ctx.fillStyle = '#0e151e';
    ctx.fillRect(ox, oy, room.width * scale, room.height * scale);

    // 1m grid
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.06)';
    ctx.lineWidth = 1;
    ctx.font = '9.5px "JetBrains Mono", monospace';
    ctx.fillStyle = '#475569';
    for (let mx = 0; mx <= room.width; mx += 1) {
      const x = ox + mx * scale;
      ctx.beginPath();
      ctx.moveTo(x, oy);
      ctx.lineTo(x, oy + room.height * scale);
      ctx.stroke();
      ctx.fillText(`${mx}m`, x - 6, oy - 6);
    }
    for (let my = 0; my <= room.height; my += 1) {
      const y = oy + my * scale;
      ctx.beginPath();
      ctx.moveTo(ox, y);
      ctx.lineTo(ox + room.width * scale, y);
      ctx.stroke();
      if (my > 0) ctx.fillText(`${my}m`, ox - 20, y + 3);
    }

    // Geofence inner perimeter halo
    const gfMargin = safety?.limits?.geofence_margin_m ?? 0.28;
    if (showHalo && gfMargin > 0) {
      ctx.save();
      ctx.strokeStyle = 'rgba(14, 165, 233, 0.16)';
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1;
      ctx.strokeRect(
        ox + gfMargin * scale,
        oy + gfMargin * scale,
        (room.width - gfMargin * 2) * scale,
        (room.height - gfMargin * 2) * scale
      );
      ctx.restore();
    }

    // Charging dock
    if (room.charging_dock) {
      const d = room.charging_dock;
      const dp = w2s(d.x, d.y);
      const radPx = d.radius * scale;
      ctx.save();
      ctx.beginPath();
      ctx.arc(dp.sx, dp.sy, radPx, 0, Math.PI * 2);
      ctx.fillStyle = robot.is_docked ? 'rgba(56, 189, 248, 0.22)' : 'rgba(56, 189, 248, 0.08)';
      ctx.fill();
      ctx.strokeStyle = robot.is_docked ? '#38bdf8' : 'rgba(56, 189, 248, 0.45)';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#38bdf8';
      ctx.font = '600 9px "JetBrains Mono", monospace';
      ctx.textAlign = 'center';
      ctx.fillText(robot.is_docked ? 'CHARGING' : d.label, dp.sx, dp.sy + radPx + 10);
      ctx.restore();
    }

    // Restricted Zone
    if (room.restricted_zone) {
      const rz = room.restricted_zone;
      const rx = ox + rz.x * scale;
      const ry = oy + rz.y * scale;
      const rw = rz.width * scale;
      const rh = rz.height * scale;
      const alertActive = sensors?.user_in_restricted;
      ctx.save();
      ctx.fillStyle = alertActive ? 'rgba(244, 63, 94, 0.16)' : 'rgba(245, 158, 11, 0.06)';
      ctx.fillRect(rx, ry, rw, rh);
      ctx.strokeStyle = alertActive ? 'rgba(244, 63, 94, 0.85)' : 'rgba(245, 158, 11, 0.45)';
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 1.4;
      ctx.strokeRect(rx, ry, rw, rh);
      ctx.setLineDash([]);
      ctx.font = '600 9px "JetBrains Mono", monospace';
      ctx.fillStyle = alertActive ? '#fda4af' : 'rgba(251, 191, 36, 0.8)';
      ctx.fillText(alertActive ? 'ALERT: INTRUSION' : rz.label, rx + 6, ry + 13);
      ctx.restore();
    }

    // Obstacles
    for (const obs of room.obstacles || []) {
      const bx = ox + obs.x * scale;
      const by = oy + obs.y * scale;
      const bw = obs.width * scale;
      const bh = obs.height * scale;
      ctx.fillStyle = obs.custom ? '#1e293b' : '#18212c';
      ctx.fillRect(bx, by, bw, bh);
      ctx.strokeStyle = obs.custom ? 'rgba(56, 189, 248, 0.45)' : 'rgba(148, 163, 184, 0.34)';
      ctx.lineWidth = 1.3;
      ctx.strokeRect(bx, by, bw, bh);
      ctx.font = '500 9px "Inter", sans-serif';
      ctx.fillStyle = '#94a3b8';
      ctx.textAlign = 'center';
      ctx.fillText(obs.label, bx + bw / 2, by + bh / 2 + 3);
      ctx.textAlign = 'left';
    }

    // Breadcrumb trail
    if (robot.trail?.length > 1) {
      ctx.save();
      ctx.beginPath();
      robot.trail.forEach(([tx, ty], i) => {
        const p = w2s(tx, ty);
        if (i === 0) ctx.moveTo(p.sx, p.sy);
        else ctx.lineTo(p.sx, p.sy);
      });
      ctx.strokeStyle = 'rgba(34, 211, 238, 0.24)';
      ctx.lineWidth = 1.8;
      ctx.stroke();
      ctx.restore();
    }

    // A* Path
    if (showPath && robot.planned_path?.length > 1) {
      ctx.save();
      ctx.beginPath();
      robot.planned_path.forEach(([px, py], i) => {
        const p = w2s(px, py);
        if (i === 0) ctx.moveTo(p.sx, p.sy);
        else ctx.lineTo(p.sx, p.sy);
      });
      ctx.strokeStyle = 'rgba(34, 211, 238, 0.72)';
      ctx.lineWidth = 1.6;
      ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();
    }

    // LiDAR scan fan
    const rScreen = w2s(robot.x, robot.y);
    if (showLidar && sensors?.rays?.length > 0) {
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(rScreen.sx, rScreen.sy);
      for (const ray of sensors.rays) {
        const hit = w2s(ray.hx, ray.hy);
        ctx.lineTo(hit.sx, hit.sy);
      }
      ctx.closePath();
      ctx.fillStyle = 'rgba(34, 211, 238, 0.07)';
      ctx.fill();
      for (const ray of sensors.rays) {
        if (ray.distance < 5.2) {
          const hit = w2s(ray.hx, ray.hy);
          ctx.beginPath();
          ctx.arc(hit.sx, hit.sy, 1.8, 0, Math.PI * 2);
          ctx.fillStyle = ray.distance < 0.7 ? '#fb7185' : ray.distance < 1.4 ? '#fbbf24' : '#22d3ee';
          ctx.fill();
        }
      }
      ctx.restore();
    }

    // Trash items
    for (const item of entities?.trash || []) {
      const p = w2s(item.x, item.y);
      ctx.save();
      ctx.translate(p.sx, p.sy);
      ctx.fillStyle = 'rgba(251, 146, 60, 0.18)';
      ctx.strokeStyle = '#fb923c';
      ctx.lineWidth = 1.3;
      ctx.fillRect(-6, -6, 12, 12);
      ctx.strokeRect(-6, -6, 12, 12);
      ctx.font = '8.5px "JetBrains Mono", monospace';
      ctx.fillStyle = '#cbd5e1';
      ctx.textAlign = 'center';
      ctx.fillText(item.id, 0, 15);
      ctx.restore();
    }

    // User beacon
    if (entities?.user) {
      const u = w2s(entities.user.x, entities.user.y);
      ctx.save();
      ctx.beginPath();
      ctx.arc(u.sx, u.sy, 14, 0, Math.PI * 2);
      ctx.strokeStyle = sensors?.user_in_restricted ? 'rgba(244, 63, 94, 0.7)' : 'rgba(56, 189, 248, 0.45)';
      ctx.lineWidth = 1.5;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(u.sx, u.sy, 8.5, 0, Math.PI * 2);
      ctx.fillStyle = sensors?.user_in_restricted ? '#f43f5e' : '#0284c7';
      ctx.fill();
      ctx.font = '600 8.5px "JetBrains Mono", monospace';
      ctx.fillStyle = '#e2e8f0';
      ctx.textAlign = 'center';
      ctx.fillText('USER', u.sx, u.sy - 17);
      ctx.restore();
    }

    // Robot Safety Stop Halo + Chassis
    {
      const rPx = Math.max(11, robot.radius * scale);
      const stopDist = safety?.limits?.min_obstacle_stop_m ?? 0.22;
      if (showHalo) {
        const haloPx = (robot.radius + stopDist) * scale;
        ctx.save();
        ctx.beginPath();
        ctx.arc(rScreen.sx, rScreen.sy, haloPx, 0, Math.PI * 2);
        ctx.strokeStyle = safety?.estop_active ? 'rgba(244, 63, 94, 0.75)' : 'rgba(245, 158, 11, 0.28)';
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.restore();
      }

      const rad = (robot.heading * Math.PI) / 180;
      const ledHex = LED_HEX[robot.led_color] || '#22d3ee';
      ctx.save();
      ctx.translate(rScreen.sx, rScreen.sy);
      ctx.rotate(rad);
      ctx.beginPath();
      ctx.arc(0, 0, rPx, 0, Math.PI * 2);
      ctx.fillStyle = '#16202c';
      ctx.fill();
      ctx.strokeStyle = telemetry.state === 'ERROR' || safety?.estop_active ? '#f43f5e' : ledHex;
      ctx.lineWidth = 2.3;
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(rPx * 0.84, 0);
      ctx.lineTo(-rPx * 0.22, -rPx * 0.36);
      ctx.lineTo(-rPx * 0.22, rPx * 0.36);
      ctx.closePath();
      ctx.fillStyle = ledHex;
      ctx.fill();
      ctx.restore();

      if (robot.speech) {
        ctx.save();
        ctx.font = '600 9.5px "JetBrains Mono", monospace';
        const tw = ctx.measureText(robot.speech).width;
        const bw = tw + 12;
        const bx = Math.max(ox + 4, Math.min(ox + room.width * scale - bw - 4, rScreen.sx - bw / 2));
        const by = Math.max(oy + 4, rScreen.sy - rPx - 24);
        ctx.fillStyle = 'rgba(15, 21, 29, 0.94)';
        ctx.strokeStyle = ledHex;
        ctx.fillRect(bx, by, bw, 18);
        ctx.strokeRect(bx, by, bw, 18);
        ctx.fillStyle = '#f8fafc';
        ctx.fillText(robot.speech, bx + 6, by + 12.5);
        ctx.restore();
      }
    }

    ctx.strokeStyle = 'rgba(226, 232, 240, 0.4)';
    ctx.lineWidth = 2;
    ctx.strokeRect(ox, oy, room.width * scale, room.height * scale);
    ctx.restore();
  }

  const statPose = container.querySelector('#vp-stat-pose');
  const statVel = container.querySelector('#vp-stat-vel');
  const statBat = container.querySelector('#vp-stat-bat');
  const statBin = container.querySelector('#vp-stat-bin');
  const statTick = container.querySelector('#vp-stat-tick');

  return {
    setMaps(maps, activeId) {
      mapSelect.innerHTML = '';
      for (const m of maps || []) {
        const opt = document.createElement('option');
        opt.value = m.id;
        opt.textContent = m.name;
        if (m.id === activeId) opt.selected = true;
        mapSelect.appendChild(opt);
      }
    },
    isWasdActive: () => wasdEnabled,
    setWasdActive: setWasd,
    updateTelemetry(t) {
      telemetry = t;
      if (t?.map_id && mapSelect.value !== t.map_id) {
        mapSelect.value = t.map_id;
      }
      if (t?.robot) {
        statPose.textContent = `Pose: (${t.robot.x.toFixed(1)}, ${t.robot.y.toFixed(1)}) ${Math.round(t.robot.heading)}°`;
        statVel.textContent = `Vel: ${Number(t.robot.vel_mps || 0).toFixed(2)} m/s`;
        statBat.textContent = `Bat: ${t.robot.battery.toFixed(0)}%`;
        statBin.textContent = `Bin: ${t.robot.bin_capacity.toFixed(0)}%`;
        statTick.textContent = `Tick: ${t.tick} (${t.step_ms}ms)`;
      }
      requestAnimationFrame(draw);
    },
  };
}
