/* Lovelace card: live view + hold-to-rotate PTZ + WebDAV backup + full device settings.
   Entity IDs are resolved dynamically from the camera's `entities` attribute,
   so no entity IDs or personal data are hardcoded in this card. */
const DOMAIN = "qianniao_cam";
const CAMERA_UID = "qianniao_cam_lan_direct";

class QianNiaoPTZCard extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        .wrap { background: var(--card-background-color); border-radius: 12px;
                padding: 14px; box-shadow: var(--ha-card-box-shadow, 0 2px 4px rgba(0,0,0,.12)); }
        .head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
        .title { font-size: 16px; font-weight: 600; color: var(--primary-text-color); }
        .badge { font-size: 12px; padding: 2px 8px; border-radius: 10px;
                 background: var(--secondary-background-color); color: var(--secondary-text-color); }
        .body { display: flex; gap: 14px; flex-wrap: wrap; }
        .feed { flex: 1 1 380px; position: relative; border-radius: 8px; overflow: hidden;
                background: #000; min-height: 260px; display: flex; align-items: center; justify-content: center; }
        .feed img { width: 100%; height: 100%; object-fit: contain; display: block; }
        .pad { width: 210px; display: flex; flex-direction: column; align-items: center; gap: 8px; }
        .row { display: flex; gap: 8px; }
        button { width: 58px; height: 50px; border: 1px solid var(--divider-color);
                 border-radius: 10px; background: var(--secondary-background-color);
                 color: var(--primary-text-color); font-size: 20px; cursor: pointer;
                 touch-action: none; user-select: none; -webkit-user-select: none; }
        button:active, button.pressed { background: var(--primary-color); color: var(--text-primary-color, #fff); }
        button.stop { width: 124px; font-size: 14px; }
        .foot { margin-top: 10px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 12px;
                color: var(--secondary-text-color); }
        .bar { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
        .action { width: auto; padding: 0 12px; height: 32px; font-size: 12px; }
        .sec { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--divider-color); }
        .sec-title { font-size: 13px; font-weight: 600; margin-bottom: 8px; color: var(--primary-text-color); }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 8px 14px; }
        .item { display: flex; align-items: center; justify-content: space-between; gap: 8px;
                font-size: 13px; color: var(--primary-text-color); }
        select, input[type="range"] { max-width: 130px; color: var(--primary-text-color);
                background: var(--secondary-background-color); border: 1px solid var(--divider-color);
                border-radius: 6px; padding: 3px 6px; }
        .dv { font-size: 12px; color: var(--secondary-text-color); min-width: 28px; text-align: right; }
      </style>
      <div class="wrap">
        <div class="head"><div class="title">千鸟物联 · 实时画面与云台</div><div class="badge" id="status">连接中</div></div>
        <div class="body">
          <div class="feed"><img id="img" alt="千鸟物联实时画面" /></div>
          <div class="pad">
            <div class="row"><button data-dir="up-left">↖</button><button data-dir="up">↑</button><button data-dir="up-right">↗</button></div>
            <div class="row"><button data-dir="left">←</button><button data-dir="stop" class="stop">停止</button><button data-dir="right">→</button></div>
            <div class="row"><button data-dir="down-left">↙</button><button data-dir="down">↓</button><button data-dir="down-right">↘</button></div>
          </div>
        </div>
        <div class="foot">
          <label>WebDAV 实时备份 <input type="checkbox" data-switch="qianniao_cam_webdav_backup" /></label>
          <span id="bkstat"></span>
          <span id="pbstat"></span>
        </div>
        <div class="bar">
          <button class="action" data-service="backup_now">立即上传当前片段</button>
          <button class="action" data-service="refresh_settings">刷新设备设置</button>
          <button class="action" data-service="playback_today">查询今日回放</button>
          <button class="action" data-service="playback_stop">停止回放</button>
        </div>
        <div class="sec">
          <div class="sec-title">侦测与灯光</div>
          <div class="grid">
            <div class="item"><span>移动侦测</span><input type="checkbox" data-switch="qianniao_cam_motion_detect" /></div>
            <div class="item"><span>侦测灵敏度</span><select data-select="qianniao_cam_sensitivity_level"></select></div>
            <div class="item"><span>扬声器报警</span><input type="checkbox" data-switch="qianniao_cam_speaker_alarm" /></div>
            <div class="item"><span>人形监测</span><input type="checkbox" data-switch="qianniao_cam_person_detect" /></div>
            <div class="item"><span>运动跟踪</span><input type="checkbox" data-switch="qianniao_cam_motion_tracking" /></div>
            <div class="item"><span>联动跟踪</span><input type="checkbox" data-switch="qianniao_cam_link_tracking" /></div>
            <div class="item"><span>灯光设置</span><select data-select="qianniao_cam_night_vision"></select></div>
            <div class="item"><span>报警音</span><select data-select="qianniao_cam_alarm_sound"></select></div>
            <div class="item"><span>设备音量</span><input type="range" min="0" max="100" step="1" data-number="qianniao_cam_volume" /><span class="dv" id="vol"></span></div>
            <div class="item"><span>报警间隔(秒)</span><input type="range" min="0" max="600" step="10" data-number="qianniao_cam_alarm_interval" /><span class="dv" id="aint"></span></div>
            <div class="item"><span>对讲模式</span><input type="checkbox" data-switch="qianniao_cam_talk_active" /></div>
            <div class="item"><span>画面翻转</span><input type="checkbox" data-switch="qianniao_cam_video_flip" /></div>
          </div>
        </div>
      </div>`;
    this._img = this.shadowRoot.querySelector("#img");
    this._status = this.shadowRoot.querySelector("#status");
    this._bkstat = this.shadowRoot.querySelector("#bkstat");
    this._pbstat = this.shadowRoot.querySelector("#pbstat");
    this._active = null;
    this._seq = 0;
    this._camera = null;
    this._map = {};

    this.shadowRoot.querySelectorAll("input[data-switch]").forEach((el) => {
      el.addEventListener("change", () => {
        const eid = el.dataset.entity;
        if (eid) this.hass.callService("switch", el.checked ? "turn_on" : "turn_off", { entity_id: eid });
      });
    });
    this.shadowRoot.querySelectorAll("select[data-select]").forEach((el) => {
      el.addEventListener("change", () => {
        const eid = el.dataset.entity;
        if (eid) this.hass.callService("select", "select_option", { entity_id: eid, option: el.value });
      });
    });
    this.shadowRoot.querySelectorAll("input[data-number]").forEach((el) => {
      el.addEventListener("change", () => {
        const eid = el.dataset.entity;
        if (eid) this.hass.callService("number", "set_value", { entity_id: eid, value: Number(el.value) });
      });
    });

    this.shadowRoot.querySelectorAll("button[data-dir]").forEach((btn) => {
      const dir = btn.dataset.dir;
      const start = (ev) => {
        ev.preventDefault();
        if (this._active && this._active !== btn) this._release(this._active);
        this._active = btn;
        btn.classList.add("pressed");
        if (dir === "stop") {
          this.hass.callService(DOMAIN, "ptz_stop");
        } else {
          this.hass.callService(DOMAIN, "ptz_start", { direction: dir });
        }
      };
      btn.addEventListener("pointerdown", start);
      btn.addEventListener("pointerup", () => this._release(btn));
      btn.addEventListener("pointerleave", () => this._release(btn));
      btn.addEventListener("pointercancel", () => this._release(btn));
    });

    this.shadowRoot.querySelectorAll("button[data-service]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.hass.callService(DOMAIN, btn.dataset.service);
      });
    });
  }

  _release(btn) {
    if (this._active !== btn) return;
    this._active = null;
    btn.classList.remove("pressed");
    this.hass.callService(DOMAIN, "ptz_stop");
  }

  _resolve(hass) {
    if (!this._camera) {
      for (const [eid, st] of Object.entries(hass.states)) {
        if (eid.startsWith("camera.") && st.attributes && st.attributes.entities &&
            st.attributes.entities[CAMERA_UID]) {
          this._camera = eid;
          break;
        }
      }
    }
    if (this._camera) {
      this._map = hass.states[this._camera]?.attributes?.entities || {};
    }
  }

  _entity(key) { return this._map[key] || key; }

  set hass(hass) {
    this._hass = hass;
    this._resolve(hass);
    const cam = this._camera && hass.states[this._camera];
    if (cam) {
      const now = Date.now();
      if (now - (this._lastImg || 0) > 300) {
        this._lastImg = now;
        const token = cam.attributes.access_token || "";
        const url = `/api/camera_proxy/${this._camera}?token=${token}&_=${++this._seq}`;
        this._img.setAttribute("src", url);
      }
      const a = cam.attributes;
      this._status.textContent = a.online
        ? `${a.playback ? "回放中" : "直播"} · ${a.fps || 0} fps`
        : "离线";
      this._pbstat.textContent = a.playback_events
        ? `回放事件 ${a.playback_events.length} 条` : "";
    }
    this.shadowRoot.querySelectorAll("input[data-switch]").forEach((el) => {
      const eid = this._entity(el.dataset.switch);
      el.dataset.entity = eid;
      const s = hass.states[eid];
      if (s) el.checked = s.state === "on";
    });
    this.shadowRoot.querySelectorAll("select[data-select]").forEach((el) => {
      const eid = this._entity(el.dataset.select);
      el.dataset.entity = eid;
      const s = hass.states[eid];
      if (!s || !s.attributes.options) return;
      const opts = s.attributes.options;
      if (el.options.length !== opts.length || Array.from(el.options).some((o, i) => o.value !== opts[i])) {
        el.innerHTML = opts.map((o) => `<option value="${o}">${o}</option>`).join("");
      }
      el.value = s.state;
    });
    this.shadowRoot.querySelectorAll("input[data-number]").forEach((el) => {
      const eid = this._entity(el.dataset.number);
      el.dataset.entity = eid;
      const s = hass.states[eid];
      if (s) {
        el.value = s.state;
        const label = el.parentElement.querySelector(".dv");
        if (label) label.textContent = s.state;
      }
    });
    const bk = hass.states[this._entity("qianniao_cam_webdav_backup")];
    if (bk) {
      const n = bk.attributes.segments || 0;
      this._bkstat.textContent = bk.state === "on"
        ? `已上传 ${n} 个片段${bk.attributes.last_upload ? " · 最近 " + bk.attributes.last_upload.slice(11, 19) : ""}`
        : "已关闭";
    }
  }

  get hass() { return this._hass; }
  getCardSize() { return 9; }
}

customElements.define("qianniao-ptz-card", QianNiaoPTZCard);
