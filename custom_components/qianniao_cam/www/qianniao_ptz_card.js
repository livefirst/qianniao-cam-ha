/* Lovelace cards: live view + hold-to-rotate PTZ + WebDAV backup +
   continuous backup playback with draggable time scrubbing + full device settings.
   Entity IDs are resolved dynamically from the camera's `entities` attribute,
   so no entity IDs or personal data are hardcoded in this card. */
const DOMAIN = "qianniao_cam";
const CAMERA_UID = "qianniao_cam_lan_direct";

const BACKUP_SOURCES = [
  { name: "千鸟摄像头", prefix: "qianniao_cam", hevc: true },
  { name: "门锁摄像头", prefix: "lock_cam_webdav", hevc: false },
];

function fmtClock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const hh = String(Math.floor(s / 3600) % 24).padStart(2, "0");
  const mm = String(Math.floor(s / 60) % 60).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

class BackupPlayerCard extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; }
        .wrap { background: var(--card-background-color); border-radius: 12px;
                padding: 14px; box-shadow: var(--ha-card-box-shadow, 0 2px 4px rgba(0,0,0,.12)); }
        .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
        .title { font-size: 15px; font-weight: 600; color: var(--primary-text-color); }
        .tools { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; font-size: 12px; color: var(--primary-text-color); }
        select, button { font-size: 12px; color: var(--primary-text-color);
                background: var(--secondary-background-color); border: 1px solid var(--divider-color);
                border-radius: 6px; padding: 4px 8px; cursor: pointer; }
        button:disabled { opacity: .5; cursor: default; }
        button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: transparent; }
        .video { background: #000; border-radius: 8px; overflow: hidden; display: flex; align-items: center; justify-content: center; min-height: 240px; }
        .video video { width: 100%; max-height: 480px; display: block; object-fit: contain; }
        .cover { position: relative; height: 12px; margin-top: 10px; border-radius: 6px; overflow: hidden;
                 background: var(--secondary-background-color); border: 1px solid var(--divider-color); }
        .seg { position: absolute; top: 2px; bottom: 2px; background: var(--primary-color); opacity: .65; border-radius: 2px; }
        .seg.cur { opacity: 1; }
        .seek { width: 100%; margin: 6px 0 2px; accent-color: var(--primary-color); cursor: pointer; }
        .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 6px; font-size: 12px; color: var(--secondary-text-color); }
        .clock { font-variant-numeric: tabular-nums; font-weight: 600; color: var(--primary-text-color); min-width: 62px; }
        .err { color: var(--error-color, #f44336); }
        .gap { color: var(--warning-color, #ff9800); }
      </style>
      <div class="wrap">
        <div class="head">
          <div class="title">WebDAV 备份 · 连续回放</div>
          <div class="tools">
            <select id="source"></select>
            <select id="day"></select>
            <button id="reload">刷新</button>
          </div>
        </div>
        <div class="video"><video id="v" playsinline preload="auto" controls></video></div>
        <div class="cover" id="cover" title="彩色区域为已有备份片段"></div>
        <input class="seek" id="seek" type="range" min="0" max="86399" step="1" value="0" />
        <div class="row">
          <button class="primary" id="play">▶ 播放</button>
          <button id="back">-30s</button>
          <button id="fwd">+30s</button>
          <button id="latest">跳至最新</button>
          <span class="clock" id="clock">00:00:00</span>
          <label id="compatWrap">H.264 兼容 <input type="checkbox" id="compat" checked /></label>
          <label>倍速 <select id="speed">
            <option value="0.5">0.5x</option><option value="1" selected>1x</option>
            <option value="2">2x</option><option value="4">4x</option>
          </select></label>
        </div>
        <div class="row"><span id="info">加载备份列表中…</span><span class="gap" id="gap"></span><span class="err" id="err"></span></div>
      </div>`;
    const q = (id) => this.shadowRoot.querySelector(id);
    this._v = q("#v");
    this._source = q("#source");
    this._day = q("#day");
    this._seek = q("#seek");
    this._clock = q("#clock");
    this._info = q("#info");
    this._err = q("#err");
    this._gap = q("#gap");
    this._cover = q("#cover");
    this._play = q("#play");
    this._compat = q("#compat");
    this._compatWrap = q("#compatWrap");
    this._speed = q("#speed");
    this._token = 0;
    this._playing = false;
    this._dragging = false;
    this._seekPending = false;
    this._loadedSegP = null;
    this._segs = [];
    this._idx = -1;
    this._cursor = 0;
    this._loadedDay = null;

    this._source.innerHTML = BACKUP_SOURCES.map(
      (s, i) => `<option value="${i}">${s.name}</option>`
    ).join("");
    this._source.addEventListener("change", () => {
      this._applySource();
      this.load();
    });
    this._day.addEventListener("change", () => this.loadTimeline());
    q("#reload").addEventListener("click", () => this.load(true));
    this._play.addEventListener("click", () => this.togglePlay());
    q("#back").addEventListener("click", () => this.seekTo(this._cursor - 30));
    q("#fwd").addEventListener("click", () => this.seekTo(this._cursor + 30));
    q("#latest").addEventListener("click", () => {
      if (this._segs.length) this.seekTo(this._segs[this._segs.length - 1].t0);
    });
    this._compat.addEventListener("change", () => {
      this._compatWrap.style.display = this._sourceCfg().hevc ? "" : "none";
      this._reloadCurrent();
    });
    this._speed.addEventListener("change", () => {
      this._v.playbackRate = Number(this._speed.value);
    });
    this._seek.addEventListener("input", () => {
      this._dragging = true;
      this._showClock(Number(this._seek.value));
    });
    this._seek.addEventListener("change", () => {
      this._dragging = false;
      this.seekTo(Number(this._seek.value));
    });
    this._v.addEventListener("loadedmetadata", () => this._onMeta(this._token));
    this._v.addEventListener("timeupdate", () => this._onTime());
    this._v.addEventListener("ended", () => this._onEnded(this._token));
    this._v.addEventListener("error", () => {
      this._seekPending = false;
      if (this._v.src) this._err.textContent = "片段读取失败，请点刷新重试";
    });
    this._applySource();
  }

  set hass(hass) {
    if (this._hass === undefined && hass) {
      this._hass = hass;
      this.load();
      return;
    }
    this._hass = hass;
  }

  get hass() { return this._hass; }

  _sourceCfg() {
    return BACKUP_SOURCES[Number(this._source.value) || 0];
  }

  _applySource() {
    this._compatWrap.style.display = this._sourceCfg().hevc ? "" : "none";
  }

  _headers() {
    const token = this._hass && this._hass.auth && this._hass.auth.accessToken;
    return token ? { Authorization: `Bearer ${token}` } : {};
  }

  async _get(url) {
    const resp = await fetch(url, { credentials: "same-origin", headers: this._headers() });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return resp.json();
  }

  async load(force = false) {
    this._token++;
    this._playing = false;
    this._seekPending = false;
    this._loadedSegP = null;
    this._v.pause();
    this._v.removeAttribute("src");
    this._v.load();
    this._play.textContent = "▶ 播放";
    this._err.textContent = "";
    this._gap.textContent = "";
    this._info.textContent = "加载备份列表中…";
    const cfg = this._sourceCfg();
    try {
      const data = await this._get(`/api/${cfg.prefix}/backup/days`);
      const days = data.days || [];
      if (!days.length) {
        this._day.innerHTML = "";
        this._segs = [];
        this._cover.innerHTML = "";
        this._info.textContent = "暂无 WebDAV 备份记录";
        return;
      }
      const prev = this._day.value;
      this._day.innerHTML = days.map((d) => `<option value="${d}">${d}</option>`).join("");
      if (days.includes(prev)) this._day.value = prev;
      else this._day.value = days[days.length - 1];
      await this.loadTimeline(force);
    } catch (ex) {
      this._info.textContent = "";
      this._err.textContent = `读取备份索引失败: ${ex.message}`;
    }
  }

  async loadTimeline(force = false) {
    const cfg = this._sourceCfg();
    const day = this._day.value;
    if (!day) return;
    this._token++;
    this._playing = false;
    this._seekPending = false;
    this._loadedSegP = null;
    this._v.pause();
    this._play.textContent = "▶ 播放";
    this._err.textContent = "";
    this._gap.textContent = "";
    this._info.textContent = "读取时间轴…";
    try {
      const data = await this._get(
        `/api/${cfg.prefix}/backup/timeline?day=${encodeURIComponent(day)}`
      );
      this._segs = data.segments || [];
      this._loadedDay = day;
      this._idx = -1;
      this._renderCover(data.start || 0, data.end || 86399);
      if (!this._segs.length) {
        this._info.textContent = "该日期暂无备份片段";
        this._cover.innerHTML = "";
        return;
      }
      this._info.textContent = `${day} · 共 ${this._segs.length} 个片段 · 拖动时间轴或点播放`;
      this.seekTo(this._segs[0].t0);
    } catch (ex) {
      this._info.textContent = "";
      this._err.textContent = `读取时间轴失败: ${ex.message}`;
    }
  }

  _renderCover(start, end) {
    const span = Math.max(1, end - start);
    this._cover.innerHTML = this._segs.map((s, i) => {
      const left = Math.max(0, Math.min(100, ((s.t0 - start) / span) * 100));
      const width = Math.max(0.25, Math.min(100 - left, ((s.t1 - s.t0) / span) * 100));
      return `<div class="seg" data-i="${i}" style="left:${left.toFixed(3)}%;width:${width.toFixed(3)}%" title="${fmtClock(s.t0 - start)} - ${fmtClock(s.t1 - start)}"></div>`;
    }).join("");
  }

  _showClock(sec) {
    this._clock.textContent = fmtClock(sec);
  }

  _dayStart() {
    const [y, m, d] = (this._day.value || "1970-01-01").split("-").map(Number);
    return new Date(y, m - 1, d).getTime() / 1000;
  }

  _findIndex(t) {
    const segs = this._segs;
    if (!segs.length) return -1;
    for (let i = 0; i < segs.length; i++) {
      if (t >= segs[i].t0 && t <= segs[i].t1) return i;
    }
    let best = 0;
    let dist = Infinity;
    for (let i = 0; i < segs.length; i++) {
      const mid = (segs[i].t0 + segs[i].t1) / 2;
      const d = Math.abs(mid - t);
      if (d < dist) { dist = d; best = i; }
    }
    return best;
  }

  seekTo(t) {
    t = Number(t);
    // Slider events pass seconds-of-day (0..86399); other callers pass epoch.
    if (Number.isFinite(t) && t < 1e7) t = this._dayStart() + t;
    const i = this._findIndex(t);
    if (i < 0) return;
    const seg = this._segs[i];
    this._idx = i;
    this._cursor = t;
    this._markCover(i);
    const offset = Math.max(0, Math.min(t - seg.t0, Math.max(0, seg.dur - 0.2)));
    this._loadSegment(i, offset);
  }

  _markCover(i) {
    this._cover.querySelectorAll(".seg.cur").forEach((e) => e.classList.remove("cur"));
    const el = this._cover.querySelector(`.seg[data-i="${i}"]`);
    if (el) el.classList.add("cur");
  }

  async _segUrl(seg) {
    const cfg = this._sourceCfg();
    const h264 = cfg.hevc && this._compat.checked ? 1 : 0;
    const day = encodeURIComponent(this._loadedDay || this._day.value);
    const p = encodeURIComponent(seg.p);
    const data = await this._get(
      `/api/${cfg.prefix}/backup/sign?day=${day}&p=${p}&h264=${h264}`
    );
    return data.url;
  }

  async _loadSegment(i, offset) {
    const seg = this._segs[i];
    if (!seg) return;
    this._err.textContent = "";
    this._info.textContent = `${this._day.value} · 片段 ${i + 1}/${this._segs.length} · ${seg.name}`;
    if (this._loadedSegP === seg.p && this._v.src) {
      // 同片段内拖动：直接原生 seek（服务端 Range 已验证），无需重载
      this._seekPending = false;
      const dur = Number(this._v.duration);
      const cap = Number.isFinite(dur) && dur > 0 ? dur - 0.15 : offset;
      const off = Math.max(0, Math.min(offset, Math.max(0, cap)));
      try { this._v.currentTime = off; } catch (e) { }
      if (this._playing) this._v.play().catch(() => { });
      return;
    }
    const tok = ++this._token;
    this._v.pause();
    this._pendingOffset = offset;
    this._pendingToken = tok;
    this._seekPending = true;
    try {
      const url = await this._segUrl(seg);
      if (tok !== this._pendingToken) return;
      this._loadedSegP = null;
      this._v.src = url;
      this._v.load();
      this._v.playbackRate = Number(this._speed.value);
    } catch (ex) {
      if (tok === this._pendingToken) { this._seekPending = false; this._err.textContent = `获取播放地址失败: ${ex.message}`; }
    }
  }

  _applyOffset() {
    const v = this._v;
    const off = Math.max(0, this._pendingOffset || 0);
    try {
      if (v.seekable && v.seekable.length) {
        const s0 = v.seekable.start(0);
        const s1 = v.seekable.end(v.seekable.length - 1);
        const target = Math.min(off, Math.max(0, s1 - 0.15));
        if (target >= s0 && target <= s1) {
          v.currentTime = target;
          return true;
        }
        return false;
      }
      v.currentTime = off;
      return true;
    } catch (e) { return false; }
  }

  _onMeta(tok) {
    if (tok !== this._pendingToken) return;
    const seg = this._segs[this._idx];
    if (!seg) return;
    const real = Number(this._v.duration);
    if (Number.isFinite(real) && real > 0) {
      // Refine approximate timeline duration with the real container duration.
      seg.dur = real;
      seg.t0 = seg.t1 - real;
      seg.approx = false;
      this._markCover(this._idx);
    }
    if (this._applyOffset()) {
      this._seekPending = false;
      this._loadedSegP = seg.p;
      if (this._playing) this._v.play().catch(() => { });
      return;
    }
    if (this._offsetRetry) this._v.removeEventListener("progress", this._offsetRetry);
    this._offsetRetry = () => {
      if (tok !== this._pendingToken) {
        this._v.removeEventListener("progress", this._offsetRetry);
        return;
      }
      if (this._applyOffset()) {
        this._seekPending = false;
        this._loadedSegP = seg.p;
        this._v.removeEventListener("progress", this._offsetRetry);
        if (this._playing) this._v.play().catch(() => { });
      }
    };
    this._v.addEventListener("progress", this._offsetRetry);
  }

  _onTime() {
    const seg = this._segs[this._idx];
    if (!seg || this._dragging || this._seekPending) return;
    const real = Number(this._v.duration);
    const ratio = Number.isFinite(real) && real > 0 ? seg.dur / real : 1;
    this._cursor = seg.t0 + this._v.currentTime * ratio;
    const sec = Math.max(0, Math.min(86399, this._cursor - this._dayStart()));
    this._seek.value = String(Math.round(sec));
    this._showClock(sec);
  }

  _onEnded(tok) {
    if (tok !== this._pendingToken) return;
    const next = this._idx + 1;
    if (next < this._segs.length) {
      const gap = this._segs[next].t0 - (this._segs[this._idx]?.t1 || this._segs[next].t0);
      if (gap > 120) this._gap.textContent = `跳过 ${Math.round(gap / 60)} 分钟无备份`;
      else this._gap.textContent = "";
      this._idx = next;
      this._cursor = this._segs[next].t0;
      this._markCover(next);
      this._loadSegment(next, 0);
    } else {
      this._playing = false;
      this._play.textContent = "▶ 播放";
      this._info.textContent = `${this._day.value} · 已播放到最后一个片段`;
    }
  }

  togglePlay() {
    if (!this._segs.length) return;
    if (this._playing) {
      this._playing = false;
      this._v.pause();
      this._play.textContent = "▶ 播放";
      return;
    }
    this._playing = true;
    this._play.textContent = "⏸ 暂停";
    if (!this._v.src) this.seekTo(this._cursor);
    else this._v.play().catch((ex) => {
      this._err.textContent = "浏览器无法播放此格式，请勾选 H.264 兼容";
      this._playing = false;
      this._play.textContent = "▶ 播放";
    });
  }

  _reloadCurrent() {
    if (this._idx >= 0 && this._segs[this._idx]) {
      this.seekTo(this._cursor);
    }
  }

  getCardSize() { return 10; }
}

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
          <div class="sec-title">WebDAV 备份 · 连续回放（可拖动时间）</div>
          <qianniao-backup-player></qianniao-backup-player>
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
    const player = this.shadowRoot.querySelector("qianniao-backup-player");
    if (player) player.hass = hass;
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
  getCardSize() { return 16; }
}

customElements.define("qianniao-backup-player", BackupPlayerCard);
customElements.define("qianniao-ptz-card", QianNiaoPTZCard);
