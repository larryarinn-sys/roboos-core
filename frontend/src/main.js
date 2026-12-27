/**
 * RoboOS 2.0 Desktop Shell Bootstrapper
 * Coordinates WSClient, TopBar, WindowFrames, and all 5 modular OS apps.
 */

import { RoboOSClient } from './api/ws_client.js';
import { mountCommandTerminal } from './apps/CommandTerminal.js';
import { mountHardwareManager } from './apps/HardwareManager.js';
import { mountInspectorApp } from './apps/InspectorApp.js';
import { mountSkillStoreApp } from './apps/SkillStoreApp.js';
import { mountViewportApp } from './apps/ViewportApp.js';
import { createTopBar } from './components/TopBar.js';
import { createWindowFrame } from './components/WindowFrame.js';

function bootstrapRoboOS() {
  const root = document.getElementById('root');
  if (!root) return;

  const client = new RoboOSClient();
  const windows = new Map();
  const visibility = new Map();

  function focusWindow(winId) {
    for (const [id, wf] of windows.entries()) {
      wf.setFocused(id === winId);
    }
  }

  const topBar = createTopBar({
    onRun: () => client.control('run', { code: inspectorApp.getCode() }),
    onPause: () => client.control('pause'),
    onStep: () => client.control('step', { code: inspectorApp.getCode() }),
    onReset: () => client.control('reset'),
    onEstop: () => client.triggerEstop('TopBar Operator E-STOP'),
    onClearEstop: () => client.clearEstop(true),
    onChangeSpeed: (spd) => client.setSpeed(spd),
    onToggleApp: (appId) => {
      const wf = windows.get(appId);
      if (!wf) return true;
      const next = !(visibility.get(appId) ?? true);
      visibility.set(appId, next);
      wf.setVisible(next);
      if (next) focusWindow(appId);
      return next;
    },
  });

  const desktop = document.createElement('main');
  desktop.className = 'os-desktop-grid';

  // Row 1 spans across left+center for CommandTerminal, right side stacks Hardware + SkillStore
  const winTerminal = createWindowFrame({
    id: 'terminal',
    title: 'Command Terminal (System 2)',
    badge: 'Planner + Heal',
    gridColumn: '1 / 3',
    gridRow: '1 / 2',
    onFocus: focusWindow,
  });

  const winViewport = createWindowFrame({
    id: 'viewport',
    title: '2D Physics & LiDAR Viewport',
    badge: '20 Hz Sim',
    gridColumn: '1 / 2',
    gridRow: '2 / 3',
    onFocus: focusWindow,
  });

  const winInspector = createWindowFrame({
    id: 'inspector',
    title: 'Inspector (BT + Code + HAL)',
    badge: 'System 1',
    gridColumn: '2 / 3',
    gridRow: '2 / 3',
    onFocus: focusWindow,
  });

  const rightDock = document.createElement('div');
  rightDock.className = 'flex flex-col gap-2 min-h-0 overflow-hidden';
  rightDock.style.gridColumn = '3 / 4';
  rightDock.style.gridRow = '1 / 3';

  const winHardware = createWindowFrame({
    id: 'hardware',
    title: 'Hardware Manager',
    badge: 'Manifests',
    onFocus: focusWindow,
  });
  winHardware.el.style.flex = '0.9 1 0%';

  const winSkills = createWindowFrame({
    id: 'skills',
    title: 'Skill Store & Sim-Eval',
    badge: '.roboskill',
    onFocus: focusWindow,
  });
  winSkills.el.style.flex = '1.1 1 0%';

  rightDock.append(winHardware.el, winSkills.el);
  desktop.append(winTerminal.el, winViewport.el, winInspector.el, rightDock);
  root.append(topBar.el, desktop);

  windows.set('terminal', winTerminal);
  windows.set('viewport', winViewport);
  windows.set('inspector', winInspector);
  windows.set('hardware', winHardware);
  windows.set('skills', winSkills);
  for (const id of windows.keys()) visibility.set(id, true);

  // Mount the 5 modular OS apps
  const viewportApp = mountViewportApp(winViewport.body, { client });
  const inspectorApp = mountInspectorApp(winInspector.body, { client });
  const terminalApp = mountCommandTerminal(winTerminal.body, {
    client,
    onPlanResult: (res) => {
      if (res?.code) inspectorApp.setCode(res.code);
      if (res?.behavior_tree) inspectorApp.setBehaviorTree(res.behavior_tree);
      if (res?.model) topBar.setActiveModel(`${res.provider || 'local'}:${res.model}`);
    },
  });
  const hardwareApp = mountHardwareManager(winHardware.body, {
    client,
    onManifestChanged: () => {
      skillStoreApp.refreshSkills();
    },
  });
  const skillStoreApp = mountSkillStoreApp(winSkills.body, {
    client,
    onSkillActivated: (skill) => {
      if (skill?.behavior_tree) {
        inspectorApp.setBehaviorTree(skill.behavior_tree);
        terminalApp.setBehaviorTree(skill.behavior_tree);
      }
    },
  });

  // Keyboard WASD teleop when enabled
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      viewportApp.setWasdActive(false);
      return;
    }
    if (!viewportApp.isWasdActive()) return;
    const tag = document.activeElement?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    const k = e.key.toLowerCase();
    if (k === 'w' || e.key === 'ArrowUp') { e.preventDefault(); client.sendTeleop(0.85, 0); }
    else if (k === 's' || e.key === 'ArrowDown') { e.preventDefault(); client.sendTeleop(-0.6, 0); }
    else if (k === 'a' || e.key === 'ArrowLeft') { e.preventDefault(); client.sendTeleop(0.25, -20); }
    else if (k === 'd' || e.key === 'ArrowRight') { e.preventDefault(); client.sendTeleop(0.25, 20); }
  });

  // Subscribe to WS client events
  client.on('connection', ({ connected }) => {
    topBar.setConnection(connected);
  });

  client.on('telemetry', (t) => {
    topBar.updateTelemetry(t);
    viewportApp.updateTelemetry(t);
    inspectorApp.updateTelemetry(t);
    hardwareApp.updateTelemetry(t);
  });

  // Bootstrap REST data & start WebSocket telemetry
  Promise.all([
    client.getStatus(),
    client.getManifests(),
    client.getSkills(),
  ])
    .then(([status, manifestsData, skillsData]) => {
      if (status.maps) viewportApp.setMaps(status.maps, status.map_id);
      if (status.initial_code) inspectorApp.setCode(status.initial_code);
      if (status.behavior_tree) {
        inspectorApp.setBehaviorTree(status.behavior_tree);
        terminalApp.setBehaviorTree(status.behavior_tree);
      } else if (status.presets?.[0]?.behavior_tree) {
        inspectorApp.setBehaviorTree(status.presets[0].behavior_tree);
        terminalApp.setBehaviorTree(status.presets[0].behavior_tree);
      }
      if (status.presets?.[0]?.prompt) {
        terminalApp.setPrompt(status.presets[0].prompt);
      }
      if (status.ollama) {
        topBar.setActiveModel(
          status.ollama.available ? `ollama:${status.ollama.active_model}` : 'local-bt'
        );
      }
      if (manifestsData?.manifests) {
        hardwareApp.setManifests(
          manifestsData.manifests,
          manifestsData.active_manifest_id,
          manifestsData.active_manifest
        );
      }
      if (skillsData?.skills) {
        skillStoreApp.setSkills(skillsData.skills);
      }
    })
    .catch((err) => {
      console.error('RoboOS bootstrap error:', err);
    });

  client.connect();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrapRoboOS);
} else {
  bootstrapRoboOS();
}
