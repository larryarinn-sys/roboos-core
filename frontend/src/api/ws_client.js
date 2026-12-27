/**
 * RoboOS 2.0 WebSocket + REST RPC Client
 * Handles persistent WebSocket telemetry streaming, request-response RPC over WS
 * with HTTP fallback, and all REST APIs for manifests, skills, safety, and evals.
 */

export class RoboOSClient {
  constructor() {
    this.ws = null;
    this.connected = false;
    this._alive = true;
    this._reqSeq = 1;
    this._pending = new Map();
    this._reconnectTimer = null;
    this._listeners = {
      telemetry: new Set(),
      connection: new Set(),
      error: new Set(),
    };
  }

  on(event, handler) {
    if (this._listeners[event]) {
      this._listeners[event].add(handler);
    }
    return () => this._listeners[event]?.delete(handler);
  }

  _emit(event, payload) {
    const set = this._listeners[event];
    if (!set) return;
    for (const fn of set) {
      try {
        fn(payload);
      } catch (err) {
        console.error(`[RoboOSClient] listener error (${event}):`, err);
      }
    }
  }

  connect() {
    this._alive = true;
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${window.location.host}/ws`);
    this.ws = ws;

    ws.onopen = () => {
      this.connected = true;
      this._emit('connection', { connected: true });
    };

    ws.onmessage = (evt) => {
      let data;
      try {
        data = JSON.parse(evt.data);
      } catch {
        return;
      }

      if (data.type === 'telemetry') {
        this._emit('telemetry', data);
      } else if (data.type === 'rpc_result' && data.req_id) {
        const pending = this._pending.get(data.req_id);
        if (pending) {
          clearTimeout(pending.timer);
          this._pending.delete(data.req_id);
          pending.resolve(data.data);
        }
      } else if (data.type === 'error') {
        this._emit('error', data);
      }
    };

    ws.onclose = () => {
      this.connected = false;
      this._emit('connection', { connected: false });
      for (const [, p] of this._pending) {
        clearTimeout(p.timer);
        p.reject(new Error('WebSocket connection closed'));
      }
      this._pending.clear();
      if (this._alive) {
        clearTimeout(this._reconnectTimer);
        this._reconnectTimer = setTimeout(() => this.connect(), 1200);
      }
    };

    ws.onerror = () => {
      try {
        ws.close();
      } catch {
        // ignore close failure
      }
    };
  }

  destroy() {
    this._alive = false;
    clearTimeout(this._reconnectTimer);
    if (this.ws) {
      this.ws.close();
    }
  }

  async _fetchJson(url, options = {}) {
    const resp = await fetch(url, options);
    const data = await resp.json();
    return { status: resp.status, ok: resp.ok, data };
  }

  async wsRpc(wsPayload, httpUrl, httpBody) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      const reqId = `req_${this._reqSeq++}`;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          this._pending.delete(reqId);
          reject(new Error('WebSocket RPC timed out'));
        }, 25000);
        this._pending.set(reqId, { resolve, reject, timer });
        this.ws.send(JSON.stringify({ ...wsPayload, req_id: reqId }));
      });
    }
    const res = await this._fetchJson(httpUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(httpBody),
    });
    return res.data;
  }

  sendWsFireAndForget(payload, httpFallbackAction = null) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
      return;
    }
    if (httpFallbackAction) {
      fetch('/api/control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(httpFallbackAction),
      }).catch(() => {});
    }
  }

  // ---- OS & Telemetry APIs ----

  async getStatus() {
    const { data } = await this._fetchJson('/api/status');
    return data;
  }

  async getManifests() {
    const { data } = await this._fetchJson('/api/manifests');
    return data;
  }

  async selectManifest(manifestId) {
    return this.wsRpc(
      { action: 'select_manifest', manifest_id: manifestId },
      '/api/manifests/select',
      { manifest_id: manifestId }
    );
  }

  async getSkills() {
    const { data } = await this._fetchJson('/api/skills');
    return data;
  }

  async setSkillPermissions(skillId, permissions, grant = true) {
    const { data } = await this._fetchJson(
      `/api/skills/${encodeURIComponent(skillId)}/permissions`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ permissions, grant }),
      }
    );
    return data;
  }

  async runSkill(skillId, grantPermissions = false) {
    const res = await this._fetchJson(
      `/api/skills/${encodeURIComponent(skillId)}/run`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ grant_permissions: grantPermissions }),
      }
    );
    return { status: res.status, ...res.data };
  }

  async installSkillFile(file, overwrite = true) {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('overwrite', String(overwrite));
    const { data } = await this._fetchJson(`/api/skills/install?overwrite=${overwrite}`, {
      method: 'POST',
      body: fd,
    });
    return data;
  }

  async generate(prompt, provider = 'auto', model = null) {
    return this.wsRpc(
      { action: 'generate', prompt, provider, model },
      '/api/generate',
      { prompt, provider, model }
    );
  }

  async healFailure(payload = {}) {
    const { data } = await this._fetchJson('/api/planner/heal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    return data;
  }

  async loadCode(code) {
    return this.wsRpc({ action: 'load', code }, '/api/load', { code });
  }

  async explainCode(code) {
    return this.wsRpc({ action: 'explain', code }, '/api/explain', { code });
  }

  async control(action, extra = {}) {
    return this.wsRpc(
      { action: 'control', control_action: action, ...extra },
      '/api/control',
      { action, ...extra }
    );
  }

  async triggerEstop(reason = 'Operator E-STOP') {
    const { data } = await this._fetchJson('/api/safety/estop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active: true, reason }),
    });
    return data;
  }

  async clearEstop(operatorConfirm = true) {
    const { data } = await this._fetchJson('/api/safety/estop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active: false, operator_confirm: operatorConfirm }),
    });
    return data;
  }

  async runSimEval(skillId = null, numRooms = 5, seed = 42) {
    const { data } = await this._fetchJson('/api/eval/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ skill_id: skillId, num_rooms: numRooms, seed }),
    });
    return data;
  }

  async getEpisodes(limit = 20) {
    const { data } = await this._fetchJson(`/api/episodes?limit=${limit}`);
    return data;
  }

  // ---- High-Frequency Interactive Viewport Helpers ----

  sendTeleop(throttle, steer) {
    this.sendWsFireAndForget(
      { action: 'teleop', throttle, steer },
      { action: 'teleop', throttle, steer }
    );
  }

  setSpeed(speed) {
    this.sendWsFireAndForget(
      { action: 'set_speed', speed },
      { action: 'set_speed', speed }
    );
  }

  switchMap(mapId) {
    this.sendWsFireAndForget(
      { action: 'switch_map', map_id: mapId },
      { action: 'switch_map', map_id: mapId }
    );
  }

  moveUser(x, y) {
    this.sendWsFireAndForget({ action: 'move_user', x, y });
  }

  moveRobot(x, y) {
    this.sendWsFireAndForget({ action: 'move_robot', x, y });
  }

  addTrash(x, y) {
    this.sendWsFireAndForget({ action: 'add_trash', x, y });
  }

  addObstacle(x, y) {
    this.sendWsFireAndForget({ action: 'add_obstacle', x, y });
  }

  removeObstacle(x, y) {
    this.sendWsFireAndForget({ action: 'remove_obstacle', x, y });
  }
}
