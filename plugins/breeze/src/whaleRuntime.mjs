/*
 * Timeline port of dsh-whale-widget 0.4.2 (whale-widget.js).
 * https://github.com/MeteorNOX/DeepSeek-Balance-Whale-Widget
 *
 * MIT License
 * 
 * Copyright (c) 2026 MeteorNOX
 * 
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 * 
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 * 
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
// Deliberate migration exception to the file-size guideline: retain the mature
// widget's animation/editor code together to preserve its established behavior.
// Host effects are owned by lifetime; application integration stays in host.mjs.
import {bubbleDefaultFirstModules, bubbleDefaultQueue, bubbleDefaultRandomLines, bubbleDefaultSecondModules, restoreImportedBubbleQueue} from './petBubbleDefaults.mjs';

import {RequestFailure} from './host.mjs';
import {bindDialogMotion} from './dialogMotion.mjs';
import {bindPetAbout} from './petAbout.mjs';
import {createClockReadout, mountFloatingClock} from './petClock.mjs';
import {frameSvgClean} from './petFrameShape.mjs';

export function mountWhaleRuntime({ openWorkbench, onClockOpen, openBackground, host, scopedHost = host, lifetime } = {}) {
  const {requestJson, reportDiagnostic, request: fetch} = scopedHost;
  const {setTimeout, clearTimeout, setInterval, clearInterval, requestAnimationFrame, cancelAnimationFrame} = lifetime;
  // Upstream document binding guards belong to this runtime instance, not the host window.
  const runtimeFlags = {};
  const desktopSnap = host.desktop === true;
  const editorDialogs = new WeakMap();
  function showEditor(layer, detachOnClose = false) {
    let motion = editorDialogs.get(layer);
    if (!motion) {
      motion = bindDialogMotion(layer, layer.firstElementChild, () => {
        layer.style.display = 'flex';
      }, () => {
        layer.style.display = 'none';
        if (detachOnClose) dshwBodyDetach(layer);
      }, lifetime);
      editorDialogs.set(layer, motion);
    }
    motion.open();
  }
  function hideEditor(layer) { editorDialogs.get(layer)?.close(); }
  function editorOpen(layer) { return layer?.dataset.state === 'open'; }
  let timelineClock = {
    time: '—',
    frame: '—',
    source: '游戏未链接'
  };
  lifetime.add(() => {
    try { dshwvAudioCtx?.close().catch(error => reportDiagnostic('ui.asset_unavailable', error)); } catch {}
    try { audioCropCtx?.close().catch(error => reportDiagnostic('ui.asset_unavailable', error)); } catch {}
  });
  var dshwvAudioCtx = null;
  var DSHW_AUDIO_IDLE_MS = 6e4;
  var dshwvAudioSuspendT = null;
  function dshwvAudioSuspendNow() {
    try {
      if (dshwvAudioSuspendT) {
        clearTimeout(dshwvAudioSuspendT);
        dshwvAudioSuspendT = null;
      }
      if (dshwvAudioCtx && dshwvAudioCtx.state === 'running') dshwvAudioCtx.suspend().catch(err => reportDiagnostic('ui.asset_unavailable', err));
    } catch (err) {}
  }
  function dshwvAudioIdleArm() {
    try {
      if (dshwvAudioSuspendT) clearTimeout(dshwvAudioSuspendT);
      dshwvAudioSuspendT = setTimeout(function () {
        dshwvAudioSuspendT = null;
        dshwvAudioSuspendNow();
      }, DSHW_AUDIO_IDLE_MS);
    } catch (err) {}
  }
  function dshwvSoundOff() {
    try {
      return typeof soundOn !== 'undefined' && soundOn === false;
    } catch (err) {
      return false;
    }
  }
  function dshwvAudio() {
    if (lifetime.disposed) return null;
    try {
      if (!dshwvAudioCtx) {
        var AC = window.AudioContext || window.webkitAudioContext;
        dshwvAudioCtx = new AC({
          latencyHint: 'interactive'
        });
      }
      if (dshwvAudioCtx.state === 'suspended')
        try {
          dshwvAudioCtx.resume().catch(err => reportDiagnostic('ui.asset_unavailable', err));
        } catch (err) {}
      dshwvAudioIdleArm();
      return dshwvAudioCtx;
    } catch (err) {
      return null;
    }
  }
  var dshwvAudioBuffers = {};
  var dshwvAudioDecoded = {};
  let lastPetReadNotice = -Infinity;
  async function petRequest(url, options) {
    const editing = options?.method && options.method !== 'GET';
    const message = editing ? '桌宠更改未保存，请重试' : '桌宠资源未加载，请重试';
    try {
      const data = await requestJson(url, options, message);
      if (data?.ok !== true) throw new Error(message);
      if ((url === ROLE_URL || url.includes('/role-')) && !Array.isArray(data.roles)) throw new Error(message);
      if (url.includes('/bubble-img') && !Array.isArray(data.images)) throw new Error(message);
      if (url === AUDIO_URL && !Array.isArray(data.fragments)) throw new Error(message);
      if (url === BUBBLE_URL && !(data.config === null && !editing)
          && !(Array.isArray(data.config?.items) && (data.config.lib === undefined || Array.isArray(data.config.lib)))) throw new Error(message);
      return data;
    } catch (error) {
      void reportDiagnostic('ui.request_failed', error);
      if (editing || performance.now() - lastPetReadNotice >= 90000) {
        if (!editing) lastPetReadNotice = performance.now();
        dshwvToast(message, 'no');
      }
      throw error;
    }
  }
  function nowMs() {
    try {
      return typeof performance !== 'undefined' && performance.now ? performance.now() : Date.now();
    } catch (err) {
      return Date.now();
    }
  }
  function dshwvAudioBuffer(url) {
    if (!url) return Promise.reject(new Error('empty url'));
    if (!dshwvAudioBuffers[url])
      dshwvAudioBuffers[url] = fetch(url, {
        cache: 'no-store'
      })
        .then(function (r) {
          if (r.status === 204) throw new RequestFailure('此音效槽为空', 204);
          if (!r.ok) throw new RequestFailure('音频读取失败', r.status);
          return r.arrayBuffer();
        })
        .then(function (raw) {
          if (!raw || raw.byteLength < 100)
            throw new Error('音频响应只有 ' + (raw ? raw.byteLength : 0) + ' 字节（不是有效音频）');
          var c = dshwvAudio();
          if (!c) throw new Error('no audio context');
          return new Promise(function (res, rej) {
            c.decodeAudioData(raw, res, rej);
          });
        })
        .then(function (buf) {
          dshwvAudioDecoded[url] = buf;
          return buf;
        })
        .catch(function (err) {
          delete dshwvAudioBuffers[url];
          delete dshwvAudioDecoded[url];
          void reportDiagnostic('ui.asset_unavailable', err);
          throw err;
        });
    return dshwvAudioBuffers[url];
  }
  function dshwvWarm(urls) {
    if (dshwvSoundOff()) return;
    try {
      dshwvAudio();
    } catch (err) {}
    for (var i = 0; i < (urls || []).length; i++) {
      var u = urls[i];
      if (!u) continue;
      try {
        dshwvAudioBuffer(u).catch(function () {});
      } catch (err) {}
    }
  }
  function dshwvSoundStop(el) {
    el._token = (el._token || 0) + 1;
    var node = el._node;
    el._node = null;
    el._playingSince = 0;
    if (node) {
      try {
        node.onended = null;
      } catch (err) {}
      try {
        node.stop();
      } catch (err) {}
    }
  }
  var dshwvPreviewEls = [];
  var dshwvPreviewMark = 0;
  function dshwvPreviewTrack(el) {
    if (!(dshwvPreviewMark > 0)) return;
    try {
      dshwvPreviewEls.push(el);
      if (dshwvPreviewEls.length > 12)
        dshwvPreviewEls = dshwvPreviewEls.filter(function (x) {
          return x && x._node;
        });
    } catch (err) {}
  }
  function dshwvSound(url) {
    var el = {
      preload: 'auto',
      volume: 1,
      onended: null,
      loop: false,
      _url: String(url || ''),
      _node: null,
      _gain: null,
      _offset: 0,
      _token: 0,
      _playingSince: 0
    };
    Object.defineProperty(el, 'src', {
      get: function () {
        return el._url;
      },
      set: function (v) {
        dshwvSoundStop(el);
        el._url = String(v || '');
        el._offset = 0;
      }
    });
    Object.defineProperty(el, 'currentTime', {
      get: function () {
        if (el._node && el._playingSince) {
          var t = el._offset + (nowMs() - el._playingSince) / 1e3;
          var d = el.duration;
          return Math.max(0, isFinite(d) && d > 0 ? Math.min(t, d) : t);
        }
        return el._offset;
      },
      set: function (v) {
        el._offset = Number(v) || 0;
        el._playingSince = 0;
        dshwvSoundStop(el);
      }
    });
    Object.defineProperty(el, 'duration', {
      get: function () {
        var b = dshwvAudioDecoded[el._url];
        return b && isFinite(b.duration) && b.duration > 0 ? b.duration : NaN;
      }
    });
    function beginWithBuffer(c, buf, delay) {
      if (lifetime.disposed) return;
      try {
        if (!el._gain) {
          el._gain = c.createGain();
          el._gain.connect(c.destination);
        }
        el._gain.gain.value = Math.max(0, Math.min(2, Number(el.volume) || 0));
        var src = c.createBufferSource();
        src.buffer = buf;
        src.connect(el._gain);
        src.onended = function () {
          if (el._node !== src) return;
          el._node = null;
          el._playingSince = 0;
          if (typeof el.onended === 'function')
            try {
              el.onended();
            } catch (err) {}
        };
        el._node = src;
        el._playingSince = nowMs() + delay * 1e3;
        var dur = Math.max(0.001, buf.duration);
        src.start(delay > 0 ? c.currentTime + delay : 0, Math.max(0, el._offset) % dur);
      } catch (err) {
        void reportDiagnostic('ui.asset_unavailable', err);
      }
    }
    function startSound(delaySec) {
      if (dshwvSoundOff()) return Promise.resolve();
      var c = dshwvAudio();
      if (!c || !el._url) return Promise.resolve();
      var token = (el._token = (el._token || 0) + 1);
      var delay = Math.max(0, Number(delaySec) || 0);
      var cached = dshwvAudioDecoded[el._url];
      if (cached) {
        beginWithBuffer(c, cached, delay);
        return Promise.resolve();
      }
      var tryUrl = el._url;
      dshwvAudioBuffer(tryUrl)
        .then(function (buf) {
          if (token !== el._token) return;
          beginWithBuffer(c, buf, delay);
        })
        .catch(function () {
          if (!el._alt || el._url !== tryUrl || token !== el._token) return;
          var alt = el._alt;
          el._alt = '';
          el._url = alt;
          try {
            dshwvWarm([alt]);
          } catch (e) {}
          try {
            startSound(delay);
          } catch (e) {}
        });
      return Promise.resolve();
    }
    el.play = function () {
      return startSound(0);
    };
    el.playAt = function (delaySec) {
      return startSound(delaySec);
    };
    el.pause = function () {
      dshwvSoundStop(el);
    };
    el._alt = '';
    dshwvPreviewTrack(el);
    return el;
  }
  var dshwvComposing = false;
  var dshwvDeferredBody = [];
  function dshwvComposingNow() {
    return dshwvComposing === true;
  }
  try {
    lifetime.listen(document, 
      'compositionstart',
      function () {
        dshwvComposing = true;
      },
      true
    );
    lifetime.listen(document, 
      'compositionend',
      function () {
        dshwvComposing = false;
        setTimeout(function () {
          try {
            dshwvFlushDeferredBody();
          } catch (err) {}
        }, 0);
      },
      true
    );
  } catch (err) {}
  try {
    var dshwvAudioUnlock = function (ev) {
      try {
        if (dshwvComposing || (ev && (ev.isComposing === true || ev.keyCode === 229))) return;
      } catch (err) {}
      if (dshwvSoundOff()) return;
      dshwvAudio();
      try {
        document.removeEventListener('pointerdown', dshwvAudioUnlock, true);
      } catch (err) {}
      try {
        document.removeEventListener('keydown', dshwvAudioUnlock, true);
      } catch (err) {}
    };
    lifetime.listen(document, 'pointerdown', dshwvAudioUnlock, true);
    lifetime.listen(document, 'keydown', dshwvAudioUnlock, true);
    lifetime.listen(document, 'visibilitychange', function () {
      try {
        if (document.hidden) dshwvAudioSuspendNow();
      } catch (err) {}
    });
  } catch (err) {}
  var MIN_SCALE = 0.6;
  var MAX_SCALE = 2.5;
  var CLICK_SQ = 9;
  var BUBBLE_MS = 5e3;
  var SIZE_URL = '/api/pet/size.json';
  var IMG_URL = '/api/pet/image.png?v=2';
  var BUBBLE_URL = '/api/pet/bubble.json';
  var BUILTIN_FRAME_ID = 'frame_classic';
  var FRAME_W = 1026;
  var FRAME_H = 700;
  var FRAME_CLASSIC_BIG_D =
    'M 827 248 A 373 232 0 1 0 81 246 A 373 232 0 0 0 301 465 A 57 32 10 0 0 413 484 A 373 232 0 0 0 827 248 Z';
  var FRAME_CLASSIC_SMALL = [
    {
      cx: 352,
      cy: 561,
      rx: 37.5,
      ry: 26
    },
    {
      cx: 442,
      cy: 646,
      rx: 24.5,
      ry: 18
    }
  ];
  var FRAME_PRESETS = ['classic', 'roundrect', 'zigzag', 'custom'];
  var FRAME_CLASSIC_MARKUP =
    '<svg viewBox="0 0 1026 700" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg"><path class="dshwv-bshape" fill="#FFF8ED" stroke="#503735" stroke-width="18" stroke-linejoin="round" stroke-linecap="round" d="' +
    FRAME_CLASSIC_BIG_D +
    '"/><ellipse class="dshwv-b1" cx="352" cy="561" rx="37.5" ry="26" fill="#FFF8ED" stroke="#503735" stroke-width="18"/><ellipse class="dshwv-b2" cx="442" cy="646" rx="24.5" ry="18" fill="#FFF8ED" stroke="#503735" stroke-width="18"/></svg>';
  var FRAME_BOX = {
    x: 81,
    y: 15,
    w: 746,
    h: 464
  };
  var FRAME_ROUNDRECT_D =
    'M 146 15 H 762 A 65 65 0 0 1 827 80 V 414 A 65 65 0 0 1 762 479 H 146 A 65 65 0 0 1 81 414 V 80 A 65 65 0 0 1 146 15 Z';
  var FRAME_ZIGZAG_D = '';
  function frameR2(n) {
    return Math.round(Number(n) * 100) / 100;
  }
  function frameZigzagBuild() {
    try {
      var b = FRAME_BOX;
      var x0 = b.x,
        y0 = b.y,
        x1 = b.x + b.w,
        y1 = b.y + b.h;
      var tooth = b.h * 0.04;
      var unit = (2 * (b.w + b.h)) / 24;
      function oddCount(len) {
        var n = Math.max(3, Math.round(len / unit));
        if (n % 2 === 0) n++;
        return n;
      }
      var nT = oddCount(b.w);
      var nS = oddCount(b.h);
      var d = '';
      function seg(x, y) {
        d += (d ? ' L ' : 'M ') + frameR2(x) + ' ' + frameR2(y);
      }
      var i, xa, xb, ya, yb, lv;
      for (i = 0; i < nT; i++) {
        xa = x0 + (b.w * i) / nT;
        xb = x0 + (b.w * (i + 1)) / nT;
        lv = i % 2 === 0 ? y0 : y0 + tooth;
        seg(xa, lv);
        seg(xb, lv);
      }
      for (i = 0; i < nS; i++) {
        ya = y0 + (b.h * i) / nS;
        yb = y0 + (b.h * (i + 1)) / nS;
        lv = i % 2 === 0 ? x1 : x1 - tooth;
        seg(lv, ya);
        seg(lv, yb);
      }
      for (i = 0; i < nT; i++) {
        xa = x1 - (b.w * i) / nT;
        xb = x1 - (b.w * (i + 1)) / nT;
        lv = i % 2 === 0 ? y1 : y1 - tooth;
        seg(xa, lv);
        seg(xb, lv);
      }
      for (i = 0; i < nS; i++) {
        ya = y1 - (b.h * i) / nS;
        yb = y1 - (b.h * (i + 1)) / nS;
        lv = i % 2 === 0 ? x0 : x0 + tooth;
        seg(lv, ya);
        seg(lv, yb);
      }
      return d + ' Z';
    } catch (err) {
      return '';
    }
  }
  function framePresetBoxD(preset) {
    try {
      if (preset === 'roundrect') return FRAME_ROUNDRECT_D;
      if (preset === 'zigzag') {
        if (!FRAME_ZIGZAG_D) FRAME_ZIGZAG_D = frameZigzagBuild();
        return FRAME_ZIGZAG_D;
      }
    } catch (err) {}
    return '';
  }
  function frameSlotBox(frame, kind) {
    try {
      var cx, cy, hw, hh;
      if (kind === 'big') {
        cx = FRAME_BOX.x + FRAME_BOX.w / 2;
        cy = FRAME_BOX.y + FRAME_BOX.h / 2;
        hw = FRAME_BOX.w / 2;
        hh = FRAME_BOX.h / 2;
      } else {
        var base = FRAME_CLASSIC_SMALL[kind === 'small2' ? 1 : 0];
        if (!base)
          return {
            x: FRAME_BOX.x,
            y: FRAME_BOX.y,
            w: FRAME_BOX.w,
            h: FRAME_BOX.h
          };
        cx = base.cx;
        cy = base.cy;
        hw = base.rx;
        hh = base.ry;
      }
      var sc = 1;
      try {
        var sl = frame && frame.slots ? frame.slots[kind] : null;
        if (sl && isFinite(sl.scale) && Number(sl.scale) > 0) sc = Number(sl.scale);
      } catch (err) {}
      return {
        x: cx - hw * sc,
        y: cy - hh * sc,
        w: hw * 2 * sc,
        h: hh * 2 * sc
      };
    } catch (err) {
      return {
        x: 0,
        y: 0,
        w: FRAME_W,
        h: FRAME_H
      };
    }
  }
  function frameClampNum(v, a, b) {
    var n = Number(v);
    if (!isFinite(n)) n = a;
    if (n < a) n = a;
    if (n > b) n = b;
    return n;
  }
  function frameClampSlotOffsetFor(slot, box, dx, dy) {
    try {
      if (slot && slot.kind === 'image')
        return {
          dx: frameClampNum(Number(dx) || 0, -4e3, 4e3),
          dy: frameClampNum(Number(dy) || 0, -4e3, 4e3)
        };
    } catch (err) {}
    return frameClampSlotOffset(box, dx, dy);
  }
  function frameClampSlotOffset(box, dx, dy) {
    var b = box || {
      x: 0,
      y: 0,
      w: FRAME_W,
      h: FRAME_H
    };
    var minX = -b.x;
    var maxX = FRAME_W - b.x - b.w;
    var minY = -b.y;
    var maxY = FRAME_H - b.y - b.h;
    if (minX > maxX) minX = maxX = (minX + maxX) / 2;
    if (minY > maxY) minY = maxY = (minY + maxY) / 2;
    return {
      dx: frameClampNum(dx, minX, maxX),
      dy: frameClampNum(dy, minY, maxY)
    };
  }
  function frameBigTransform(slot) {
    try {
      var dx = Number(slot && slot.dx) || 0;
      var dy = Number(slot && slot.dy) || 0;
      var sc = slot && isFinite(slot.scale) ? Number(slot.scale) : 1;
      if (!dx && !dy && sc === 1) return '';
      var parts = [];
      if (dx || dy) parts.push('translate(' + frameNumStr(dx) + ' ' + frameNumStr(dy) + ')');
      if (sc !== 1) {
        var cx = FRAME_BOX.x + FRAME_BOX.w / 2;
        var cy = FRAME_BOX.y + FRAME_BOX.h / 2;
        parts.push(
          'translate(' +
            frameNumStr(cx) +
            ' ' +
            frameNumStr(cy) +
            ') scale(' +
            frameNumStr(sc) +
            ') translate(' +
            frameNumStr(-cx) +
            ' ' +
            frameNumStr(-cy) +
            ')'
        );
      }
      return parts.join(' ');
    } catch (err) {
      return '';
    }
  }
  var dshwBodyNodes = [];
  function dshwvFlushDeferredBody() {
    try {
      if (dshwvComposing || !dshwvDeferredBody.length) return;
      var list = dshwvDeferredBody.slice();
      dshwvDeferredBody.length = 0;
      for (var i = 0; i < list.length; i++)
        try {
          if (list[i] && list[i].__detach) dshwBodyDetach(list[i].el);
          else dshwBodyAppend(list[i]);
        } catch (err) {}
    } catch (err) {}
  }
  function dshwBodyAppend(el) {
    try {
      if (!el || lifetime.disposed) return el;
      if (dshwvComposing && dshwvDeferredBody.indexOf(el) < 0) {
        dshwvDeferredBody.push(el);
        return el;
      }
      lifetime.own(el);
      document.body.appendChild(el);
      if (dshwBodyNodes.indexOf(el) < 0) dshwBodyNodes.push(el);
    } catch (err) {}
    return el;
  }
  function dshwBodyDetach(el) {
    try {
      if (dshwvComposing) {
        dshwvDeferredBody.push({
          __detach: true,
          el: el
        });
        return;
      }
      var i = dshwBodyNodes.indexOf(el);
      if (i >= 0) dshwBodyNodes.splice(i, 1);
      lifetime.disown(el);
      if (el && el.parentNode) el.parentNode.removeChild(el);
    } catch (err) {}
  }
  var root = document.createElement('div');
  root.className = 'dshwv-root';
  root.classList.toggle('dshwv-electron', desktopSnap);
  var img = document.createElement('img');
  img.className = 'dshwv-img';
  var initRoleUrl = IMG_URL;
  try {
    var initRoleId = localStorage.getItem('timeline.whale.role') || '';
    if (initRoleId && initRoleId !== 'default')
      initRoleUrl = '/api/pet/role-image.png?id=' + encodeURIComponent(initRoleId);
  } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
  img.src = initRoleUrl;
  img.alt = '游戏时钟';
  img.draggable = false;
  const timelineSettings = document.createElement('button');
  timelineSettings.type = 'button';
  timelineSettings.className = 'dshwv-menu-btn dshwv-timeline-settings';
  timelineSettings.title = '微风的工具包工作台';
  timelineSettings.setAttribute('aria-label', timelineSettings.title);
  timelineSettings.textContent = '⚙︎';
  timelineSettings.addEventListener('click', () => {
    hideBubble();
    if (menuOpen) closeMenu();
    openWorkbench?.(timelineSettings);
  });
  var menuBtn = document.createElement('button');
  menuBtn.type = 'button';
  menuBtn.className = 'dshwv-menu-btn';
  menuBtn.title = '桌宠设置';
  menuBtn.innerHTML = '<span></span><span></span><span></span>';
  menuBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    toggleMenu();
  });
  var menuBox = document.createElement('div');
  menuBox.className = 'dshwv-menu';
  var menuVerEl = document.createElement('button');
  menuVerEl.type = 'button';
  menuVerEl.className = 'dshwv-ver';
  let legacyHost = false;
  function menuLabel(text) {
    var s = document.createElement('span');
    s.textContent = text;
    return s;
  }
  function menuRow() {
    var r = document.createElement('div');
    r.className = 'dshwv-menu-row';
    return r;
  }
  var scaleInput = document.createElement('input');
  scaleInput.type = 'range';
  scaleInput.min = String(MIN_SCALE);
  scaleInput.max = String(MAX_SCALE);
  scaleInput.step = '0.1';
  scaleInput.className = 'dshwv-range';
  scaleInput.value = '1.5';
  var scaleNumber = document.createElement('input');
  scaleNumber.type = 'number';
  scaleNumber.min = '1';
  scaleNumber.max = '20';
  scaleNumber.step = '1';
  scaleNumber.className = 'dshwv-number';
  scaleNumber.value = '10';
  scaleInput.addEventListener('pointerdown', function () {
    root.style.transition = 'none';
  });
  scaleInput.addEventListener('input', function () {
    setScale(scaleInput.value);
  });
  scaleInput.addEventListener('change', function () {
    root.style.transition = '';
    try {
      refreshFlip();
    } catch (err) {}
  });
  scaleNumber.addEventListener('focus', function () {
    root.style.transition = 'none';
  });
  scaleNumber.addEventListener('blur', function () {
    root.style.transition = '';
  });
  scaleNumber.addEventListener('input', function () {
    var v = Math.round(Number(scaleNumber.value));
    var s = MIN_SCALE + (Math.max(0, Math.min(20, v) - 1) * (MAX_SCALE - MIN_SCALE)) / 19;
    setScale(s);
  });
  scaleNumber.addEventListener('change', function () {
    var v = Math.round(Number(scaleNumber.value));
    var s = MIN_SCALE + (Math.max(0, Math.min(20, v) - 1) * (MAX_SCALE - MIN_SCALE)) / 19;
    setScale(s);
    root.style.transition = '';
    try {
      refreshFlip();
    } catch (err) {}
  });
  var audioGroupBtn = document.createElement('button');
  audioGroupBtn.type = 'button';
  audioGroupBtn.className = 'dshwv-audiobtn';
  audioGroupBtn.title = '选择音效组';
  var audioGroupBtnLabel = document.createElement('span');
  audioGroupBtnLabel.className = 'dshwv-btnlabel';
  audioGroupBtnLabel.textContent = '小黄鸭';
  audioGroupBtn.appendChild(audioGroupBtnLabel);
  var audioGroupPanel = document.createElement('div');
  audioGroupPanel.className = 'dshwv-audiolist';
  var audioImportBtn = document.createElement('button');
  audioImportBtn.type = 'button';
  audioImportBtn.className = 'dshwv-audioimport';
  audioImportBtn.textContent = '导入';
  audioImportBtn.title = '新建/编辑音效组';
  audioGroupBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    toggleAudioGroupPanel();
  });
  audioImportBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openAudioGroupEditor(null);
  });
  dshwBodyAppend(audioGroupPanel);
  var dshwCustSelOpen = null;
  var dshwCustSuppressAt = 0;
  function dshwCustSelClose() {
    var o = dshwCustSelOpen;
    dshwCustSelOpen = null;
    if (!o) return;
    try {
      o.menu.classList.remove('dshwv-rgbopen');
      dshwBodyDetach(o.menu);
    } catch (err) {}
  }
  if (!runtimeFlags.__dshwCustBound) {
    runtimeFlags.__dshwCustBound = true;
    lifetime.listen(document, 
      'pointerdown',
      function (e) {
        var o = dshwCustSelOpen;
        if (!o) return;
        try {
          var onBtn = !!(e.target && e.target.closest && e.target.closest('.dshwv-custbtn'));
          if (onBtn) {
            dshwCustCloseNow();
            return;
          }
          if (e.target && o.menu.contains(e.target)) return;
        } catch (err) {}
        dshwCustSelClose();
      },
      true
    );
    lifetime.listen(document, 
      'keydown',
      function (e) {
        if (dshwvComposingNow()) return;
        if (e.key === 'Escape') dshwCustCloseNow();
      },
      true
    );
    lifetime.listen(window, 'resize', function () {
      dshwCustCloseNow();
    });
  }
  function dshwCustCloseNow() {
    dshwCustSelClose();
    dshwCustSuppressAt = Date.now();
  }
  var moduleImgDrop = null;
  function dshwCustSel(sel, opts) {
    if (!sel || !sel.parentNode || sel.__dshwCust)
      return {
        sync: function () {},
        refresh: function () {}
      };
    sel.__dshwCust = true;
    var parent = sel.parentNode;
    var wrap = document.createElement('div');
    wrap.className = 'dshwv-custwrap';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'dshwv-custbtn';
    btn.title = sel.title || '';
    var lab = document.createElement('span');
    lab.className = 'dshwv-custlab';
    btn.appendChild(lab);
    parent.insertBefore(wrap, sel);
    wrap.appendChild(btn);
    wrap.appendChild(sel);
    sel.style.display = 'none';
    var menu = document.createElement('div');
    menu.className = 'dshwv-rgbmenu dshwv-custmenu';
    function labelOf(v) {
      for (var i = 0; i < sel.options.length; i++)
        if (String(sel.options[i].value) === String(v))
          return String(sel.options[i].textContent || sel.options[i].text || '');
      return '';
    }
    function sync() {
      try {
        lab.textContent = labelOf(sel.value) || '—';
        btn.disabled = !!sel.disabled;
      } catch (err) {}
    }
    function fill() {
      menu.innerHTML = '';
      var cur = sel.value;
      for (var i = 0; i < sel.options.length; i++)
        (function (opt) {
          var d = document.createElement('div');
          var lab = String(opt.textContent || opt.text || opt.value);
          if (opts && opts.scrollNames) {
            d.className = 'dshwv-rgbopt dshwv-custrow' + (String(opt.value) === String(cur) ? ' dshwv-rgbcur' : '');
            var nm = makeNameCell('dshwv-custnm', lab);
            d.appendChild(nm);
            bindNameMarquee(d, nm);
          } else {
            d.className = 'dshwv-rgbopt' + (String(opt.value) === String(cur) ? ' dshwv-rgbcur' : '');
            d.textContent = lab;
          }
          if (opts && typeof opts.isPinned === 'function' && typeof opts.onPin === 'function') {
            var pinned = !!opts.isPinned(String(opt.value));
            var pb = document.createElement('button');
            pb.type = 'button';
            pb.className = 'dshwv-custpin' + (pinned ? ' on' : '');
            pb.textContent = '📌';
            pb.title = pinned ? '取消置顶' : '置顶(排到列表最前)';
            pb.addEventListener('click', function (e) {
              e.stopPropagation();
              opts.onPin(String(opt.value));
            });
            d.appendChild(pb);
          }
          d.addEventListener('click', function (e) {
            e.stopPropagation();
            try {
              sel.value = opt.value;
            } catch (err) {}
            sync();
            dshwCustSelClose();
            try {
              sel.dispatchEvent(new Event('change'));
            } catch (err) {}
          });
          menu.appendChild(d);
        })(sel.options[i]);
    }
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (btn.disabled) return;
      if (dshwCustSuppressAt && Date.now() - dshwCustSuppressAt < 350) {
        dshwCustSuppressAt = 0;
        return;
      }
      if (dshwCustSelOpen && dshwCustSelOpen.btn === btn) {
        dshwCustSelClose();
        return;
      }
      dshwCustSelClose();
      fill();
      sync();
      if (menu.parentNode !== document.body) dshwBodyAppend(menu);
      dshwDropOpen(menu, btn);
      if (opts && typeof opts.bottom === 'function')
        try {
          var bEl = opts.bottom();
          if (bEl && bEl.getBoundingClientRect) {
            var bTop = bEl.getBoundingClientRect().top;
            var mTop = menu.getBoundingClientRect().top;
            var avail = Math.floor(bTop - mTop - 6);
            if (avail >= 40) menu.style.maxHeight = Math.min(avail, 220) + 'px';
          }
        } catch (err) {}
      dshwCustSelOpen = {
        menu: menu,
        btn: btn
      };
    });
    sync();
    return {
      sync: sync,
      refresh: function () {
        fill();
        sync();
      },
      btn: btn,
      wrap: wrap
    };
  }
  var bubbleToggle = document.createElement('input');
  bubbleToggle.type = 'checkbox';
  bubbleToggle.setAttribute('role', 'switch');
  bubbleToggle.className = 'dshwv-check';
  bubbleToggle.checked = true;
  bubbleToggle.title = '开启/关闭思考气泡';
  bubbleToggle.addEventListener('change', function () {
    setBubbleOn(bubbleToggle.checked);
  });
  var scrollGapToggle = document.createElement('input');
  scrollGapToggle.type = 'checkbox';
  scrollGapToggle.setAttribute('role', 'switch');
  scrollGapToggle.className = 'dshwv-check';
  scrollGapToggle.checked = false;
  scrollGapToggle.title = desktopSnap
    ? '有垂直滚动条占位时按设定像素避让；滚动条隐藏时直接贴边'
    : '开启后挂件右侧按设定像素避开滚动条；关闭则贴边（盖住滚动条）';
  scrollGapToggle.addEventListener('change', function () {
    setScrollGapOn(scrollGapToggle.checked);
  });
  var scrollGapInput = document.createElement('input');
  scrollGapInput.type = 'number';
  scrollGapInput.min = '0';
  scrollGapInput.step = '1';
  scrollGapInput.className = 'dshwv-number';
  scrollGapInput.value = '17';
  scrollGapInput.disabled = true;
  scrollGapInput.title = '避让滚动条的像素宽度，填 0 表示贴边';
  scrollGapInput.addEventListener('input', function () {
    setScrollGapPx(scrollGapInput.value);
  });
  scrollGapInput.addEventListener('change', function () {
    setScrollGapPx(scrollGapInput.value);
  });
  var row1 = menuRow();
  row1.appendChild(menuLabel('大小'));
  row1.appendChild(scaleInput);
  row1.appendChild(scaleNumber);
  var volInput = document.createElement('input');
  volInput.type = 'range';
  volInput.min = '0';
  volInput.max = '1';
  volInput.step = '0.05';
  volInput.className = 'dshwv-range';
  volInput.value = '1';
  var volPct = document.createElement('span');
  volPct.className = 'dshwv-volpct';
  volPct.textContent = '100%';
  volInput.addEventListener('input', function () {
    setVol(volInput.value);
  });
  var soundToggle = document.createElement('input');
  soundToggle.type = 'checkbox';
  soundToggle.setAttribute('role', 'switch');
  soundToggle.className = 'dshwv-check';
  soundToggle.checked = true;
  soundToggle.title = '音效总开关：关掉后不出声（含音效组试听），并立刻挂起音频上下文、把系统睡眠交还给你';
  soundToggle.addEventListener('change', function () {
    setSoundOn(soundToggle.checked);
  });
  var row2 = menuRow();
  row2.appendChild(menuLabel('音效与提示'));
  var soundPanelBtn = document.createElement('button');
  soundPanelBtn.type = 'button';
  soundPanelBtn.className = 'dshwv-roleimport';
  soundPanelBtn.style.flex = '1';
  soundPanelBtn.textContent = '音效/提示泡泡设置';
  soundPanelBtn.title = '按压与松开音效、音量和音效组';
  soundPanelBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openSoundSettingsPanel();
  });
  row2.appendChild(soundPanelBtn);
  var row6 = menuRow();
  row6.appendChild(menuLabel('气泡全局开关'));
  row6.appendChild(bubbleToggle);
  var bubbleCustomBtn = document.createElement('button');
  bubbleCustomBtn.type = 'button';
  bubbleCustomBtn.className = 'dshwv-roleimport';
  bubbleCustomBtn.style.flex = '1';
  bubbleCustomBtn.textContent = '按压泡泡设置';
  bubbleCustomBtn.title = '打开“按压泡泡设置”（按压时的泡泡内容与队列）';
  bubbleCustomBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openBubbleEditor();
  });
  row6.appendChild(bubbleCustomBtn);
  var menuSep1 = document.createElement('div');
  menuSep1.className = 'dshwv-menu-sep';
  var row9 = menuRow();
  row9.appendChild(menuLabel('避让滚动条'));
  row9.appendChild(scrollGapToggle);
  row9.appendChild(menuLabel('宽度'));
  row9.appendChild(scrollGapInput);
  row9.appendChild(menuLabel('px'));
  var roleBtn = document.createElement('button');
  roleBtn.type = 'button';
  roleBtn.className = 'dshwv-rolebtn';
  roleBtn.title = '选择角色';
  var roleBtnLabel = document.createElement('span');
  roleBtnLabel.className = 'dshwv-btnlabel';
  roleBtnLabel.textContent = '小微风';
  roleBtn.appendChild(roleBtnLabel);
  var rolePanel = document.createElement('div');
  rolePanel.className = 'dshwv-rolelist';
  var roleImportBtn = document.createElement('button');
  roleImportBtn.type = 'button';
  roleImportBtn.className = 'dshwv-roleimport';
  roleImportBtn.textContent = '导入';
  roleImportBtn.title = '导入自定义角色图片';
  var rowRole = menuRow();
  rowRole.appendChild(menuLabel('角色'));
  rowRole.appendChild(roleBtn);
  rowRole.appendChild(roleImportBtn);
  var roleFileInput = document.createElement('input');
  roleFileInput.type = 'file';
  roleFileInput.accept = 'image/*';
  roleFileInput.style.display = 'none';
  roleBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    toggleRolePanel();
  });
  roleImportBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    roleFileInput.click();
  });
  roleFileInput.addEventListener('change', function () {
    onRoleFileChosen(roleFileInput);
  });
  menuBox.appendChild(rowRole);
  menuBox.appendChild(row1);
  menuBox.appendChild(row2);
  menuBox.appendChild(row6);
  menuBox.appendChild(menuSep1);
  menuBox.appendChild(row9);
  var rowSnap = menuRow();
  var snapRowLabel = document.createElement('span');
  snapRowLabel.textContent = '吸附与翻转';
  var snapCustomBtn = document.createElement('button');
  snapCustomBtn.type = 'button';
  snapCustomBtn.className = 'dshwv-roleimport';
  snapCustomBtn.textContent = '自定义';
  snapCustomBtn.title = '自定义各边吸附区宽度与翻转线位置';
  snapCustomBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openSnapModal();
  });
  rowSnap.appendChild(snapRowLabel);
  rowSnap.appendChild(snapCustomBtn);
  menuBox.appendChild(rowSnap);
  var menuHideToggle = document.createElement('input');
  menuHideToggle.type = 'checkbox';
  menuHideToggle.setAttribute('role', 'switch');
  menuHideToggle.className = 'dshwv-check';
  menuHideToggle.checked = false;
  menuHideToggle.title = '启用后隐藏挂件上的菜单按钮;电脑端右键、手机端长按小微风可唤出菜单(位置不变)';
  menuHideToggle.addEventListener('change', function () {
    setMenuBtnHide(menuHideToggle.checked);
  });
  var rowHide = menuRow();
  rowHide.appendChild(menuLabel('隐藏菜单按钮'));
  rowHide.appendChild(menuHideToggle);
  menuBox.appendChild(rowHide);
  const floatingClockToggle = document.createElement('input');
  floatingClockToggle.type = 'checkbox';
  floatingClockToggle.setAttribute('role', 'switch');
  floatingClockToggle.className = 'dshwv-check';
  const clockLabel = document.createElement('label');
  clockLabel.className = rowHide.className;
  clockLabel.append(menuLabel('显示独立时钟'), floatingClockToggle);
  menuBox.appendChild(clockLabel);
  const floatingClock = mountFloatingClock(floatingClockToggle, onClockOpen, {host:scopedHost, lifetime});
  var rowRes = menuRow();
  var resOpenBtn = document.createElement('button');
  resOpenBtn.type = 'button';
  resOpenBtn.className = 'dshwv-usage-more';
  resOpenBtn.style.flex = '1';
  resOpenBtn.style.margin = '0';
  resOpenBtn.textContent = '管理';
  resOpenBtn.title = '集中管理当前导入插件的图片与音频资源';
  resOpenBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openResManager();
  });
  resOpenBtn.setAttribute('aria-label', '美术资源管理');
  resOpenBtn.setAttribute('aria-haspopup', 'dialog');
  rowRes.appendChild(menuLabel('美术资源管理'));
  rowRes.appendChild(resOpenBtn);
  menuBox.appendChild(rowRes);
  const layoutTransfer = host.layoutTransfer;
  if (layoutTransfer) {
    const originalParent = layoutTransfer.parentNode;
    const originalNext = layoutTransfer.nextSibling;
    const originalHidden = layoutTransfer.hidden;
    lifetime.add(() => {
      if (originalParent) originalParent.insertBefore(layoutTransfer, originalNext?.parentNode === originalParent ? originalNext : null);
      else layoutTransfer.remove();
      layoutTransfer.hidden = originalHidden;
    });
    menuBox.appendChild(layoutTransfer);
    layoutTransfer.hidden = false;
  }
  var menuRootView = document.createElement('div');
  menuRootView.className = 'dshwv-menuview';
  while (menuBox.firstChild) menuRootView.appendChild(menuBox.firstChild);
  menuBox.appendChild(menuRootView);
  function openSoundSettingsPanel() {
    if (openSoundSettingsPanel.active) return;
    const draft = {
      enabled: soundOn !== false && pressOn !== false,
      volume: soundVol,
      group: soundSet
    };
    const mask = document.createElement('div');
    mask.className = 'dshwv-bubmask';
    const card = document.createElement('div');
    card.className = 'dshwv-bubcard';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-label', '提示与音效设置');
    const title = document.createElement('div');
    title.className = 'dshwv-bubtitle';
    title.textContent = '提示与音效设置';
    card.appendChild(title);
    const entry = dshwvFoldEntry(card, '按压音效', {
      first: true,
      checked: draft.enabled,
      onToggle(value) {
        draft.enabled = value;
        update();
      },
      onRowClick() {
        closeAudioGroupPanel();
        stopPreview();
      }
    });
    const groupRow = menuRow();
    groupRow.append(menuLabel('按压音效组'), audioGroupBtn, audioImportBtn);
    audioImportBtn.textContent = '新建音效组';
    entry.body.appendChild(groupRow);
    const volumeRow = menuRow();
    const volume = document.createElement('input');
    Object.assign(volume, {
      type: 'range',
      min: 0,
      max: 1,
      step: 0.01,
      className: 'dshwv-range'
    });
    volume.setAttribute('aria-label', '按压音量');
    volume.oninput = () => {
      draft.volume = volume.valueAsNumber;
      update();
    };
    const pct = document.createElement('span');
    pct.className = 'dshwv-volpct';
    volumeRow.append(menuLabel('按压音量'), volume, pct);
    entry.body.appendChild(volumeRow);
    let previewAudio;
    function stopPreview() {
      if (previewAudio) dshwvSoundStop(previewAudio);
      previewAudio = null;
    }
    function preview(slot) {
      stopPreview();
      const route = soundSlotUrls(slot, draft.group);
      if (route.empty) {
        dshwvToast('这个槽位已设为静音');
        return;
      }
      const audio = dshwvSound(route.url);
      audio.volume = draft.volume;
      previewAudio = audio;
      audio.play().catch(() => {
        if (previewAudio === audio) dshwvToast('无法播放这个片段', 'no');
      });
    }
    for (const [slot, text] of [
      ['press', '试听按下'],
      ['release', '试听松开']
    ]) {
      const btn = resMkBtn('dshwv-resplay', text, false, () => preview(slot));
      volumeRow.appendChild(btn);
    }
    const actions = document.createElement('div');
    actions.className = 'dshwv-bubbtns';
    function action(text, cls, fn) {
      actions.appendChild(resMkBtn('dshwv-bubbtn dshwv-bubbtn-' + cls, text, false, fn));
    }
    const previousFocus = document.activeElement;
    dshwLayerUp(mask, 20300);
    const unreg = typeof window.dshwRegisterMask === 'function' ? window.dshwRegisterMask(mask) : null;
    const draftHooks = {
      choose(id) {
        draft.group = id;
        update();
      },
      selected() {
        return draft.group;
      }
    };
    openSoundSettingsPanel.active = draftHooks;
    function update() {
      entry.chk.checked = draft.enabled;
      audioGroupBtn.disabled = audioImportBtn.disabled = volume.disabled = !draft.enabled;
      setAudioBtnText(audioGroupName(draft.group));
      volume.value = draft.volume;
      pct.textContent = Math.round(draft.volume * 100) + '%';
      entry.summary.textContent = draft.enabled ? audioGroupName(draft.group) + ' · ' + pct.textContent : '已关闭';
    }
    function onEscape(e) {
      if (e.key !== 'Escape') return;
      if (editorOpen(audioEditMask) || audioGroupPanelOpen || editorOpen(audioCropMask))
        return;
      e.preventDefault();
      e.stopImmediatePropagation();
      close();
    }
    function close() {
      stopPreview();
      closeAudioGroupPanel();
      document.removeEventListener('keydown', onEscape, true);
      audioGroupPanel.style.zIndex = '';
      audioGroupBtn.disabled = audioImportBtn.disabled = false;
      openSoundSettingsPanel.active = null;
      setAudioBtnText(audioGroupName(soundSet));
      if (unreg) unreg();
      hideEditor(mask);
      previousFocus?.focus({
        preventScroll: true
      });
    }
    action('取消', 'no', close);
    action('恢复默认', 'no', () => {
      Object.assign(draft, {
        enabled: true,
        volume: 1,
        group: 'duck'
      });
      update();
    });
    action('保存', 'ok', () => {
      pressOn = soundOn = draft.enabled;
      soundVol = draft.volume;
      soundSet = draft.group;
      if (!audioGroups.some((g) => g.id === soundSet)) soundSet = 'duck';
      soundToggle.checked = soundOn;
      close();
      if (soundOn) applySoundSet();
      else dshwvAudioSuspendNow();
      saveConfig();
    });
    card.appendChild(actions);
    mask.appendChild(card);
    mask.addEventListener('click', (e) => {
      if (e.target === mask) close();
    });
    lifetime.listen(document, 'keydown', onEscape, true);
    audioGroupPanel.style.zIndex = String((parseInt(mask.style.zIndex, 10) || 20300) + 1);
    dshwBodyAppend(mask);
    showEditor(mask, true);
    update();
    entry.chk.focus();
  }
  function collapseSet(body, open, instant) {
    try {
      body.__dshwToggle.setAttribute('aria-expanded', String(open));
      if (open) {
        body.setAttribute('data-open', '1');
        body.style.maxHeight = instant ? 'none' : body.scrollHeight + 'px';
        body.style.opacity = '1';
        if (!instant)
          setTimeout(function () {
            try {
              if (body.getAttribute('data-open') === '1') body.style.maxHeight = 'none';
            } catch (err) {}
          }, 260);
      } else {
        body.setAttribute('data-open', '0');
        body.style.maxHeight = body.scrollHeight + 'px';
        if (!instant)
          try {
            body.offsetHeight;
          } catch (err) {}
        body.style.maxHeight = '0px';
        body.style.opacity = '0';
      }
    } catch (err) {}
  }
  function dshwvFoldEntry(host, labelText, opts) {
    opts = opts || {};
    var rowEl = document.createElement('div');
    rowEl.className = 'dshwv-menu-row';
    rowEl.style.cursor = 'pointer';
    rowEl.style.margin = opts.first ? '12px 0 2px' : '10px 0 2px';
    rowEl.style.padding = '6px 6px';
    rowEl.style.borderRadius = '6px';
    rowEl.style.background = 'rgba(108,73,63,.05)';
    rowEl.title = '点这一行展开 / 收起「' + labelText + '」' + String(opts.titleTail || '');
    var ck = null;
    if (typeof opts.onToggle === 'function') {
      ck = document.createElement('input');
      ck.type = 'checkbox';
      ck.setAttribute('role', 'switch');
      ck.className = 'dshwv-check';
      ck.checked = !!opts.checked;
      ck.title = labelText + '开关（只管开不开；下面的设置项不受影响）';
      ck.addEventListener('click', function (e) {
        try {
          e.stopPropagation();
        } catch (err) {}
      });
      ck.addEventListener('change', function () {
        try {
          opts.onToggle(!!ck.checked);
        } catch (err) {}
      });
      rowEl.appendChild(ck);
    }
    var tx = document.createElement('span');
    tx.textContent = labelText;
    rowEl.appendChild(tx);
    var sp = document.createElement('span');
    sp.style.flex = '1';
    rowEl.appendChild(sp);
    var sum = document.createElement('span');
    sum.style.fontSize = '11px';
    sum.style.color = '#503735';
    sum.style.opacity = '.7';
    sum.style.whiteSpace = 'nowrap';
    sum.style.overflow = 'hidden';
    sum.style.textOverflow = 'ellipsis';
    sum.style.maxWidth = '46%';
    sum.textContent = String(opts.summary == null ? '' : opts.summary);
    rowEl.appendChild(sum);
    var toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'ledger-disclosure ledger-fold-button';
    toggle.setAttribute('aria-label', labelText);
    toggle.setAttribute('aria-expanded', 'false');
    rowEl.appendChild(toggle);
    host.appendChild(rowEl);
    var body = document.createElement('div');
    body.style.overflow = 'hidden';
    body.style.maxHeight = '0px';
    body.style.opacity = '0';
    body.style.transition = 'max-height .24s ease, opacity .18s ease';
    body.style.flexShrink = '0';
    body.style.paddingLeft = '10px';
    body.setAttribute('data-open', '0');
    body.__dshwToggle = toggle;
    host.appendChild(body);
    rowEl.addEventListener('click', function () {
      var willOpen = body.getAttribute('data-open') !== '1';
      try {
        if (typeof opts.onRowClick === 'function') opts.onRowClick(willOpen);
      } catch (err) {}
      collapseSet(body, willOpen);
    });
    rowEl.addEventListener('mouseenter', function () {
      try {
        rowEl.style.background = 'rgba(108,73,63,.09)';
      } catch (err) {}
    });
    rowEl.addEventListener('mouseleave', function () {
      try {
        rowEl.style.background = 'rgba(108,73,63,.05)';
      } catch (err) {}
    });
    return {
      row: rowEl,
      body: body,
      summary: sum,
      chk: ck
    };
  }
  var resMaskEl = null;
  var resCardEl = null;
  function resMaskOpen() {
    try {
      if (!resMaskEl) {
        resMaskEl = document.createElement('div');
        resMaskEl.className = 'dshwv-resmask';
        resMaskEl.style.display = 'none';
        resCardEl = document.createElement('div');
        resCardEl.className = 'dshwv-usage-card dshwv-rescard';
        resCardEl.setAttribute('role', 'dialog');
        resCardEl.setAttribute('aria-labelledby', 'dshwv-resource-title');
        resMaskEl.appendChild(resCardEl);
        resMaskEl.addEventListener('click', function (e) {
          if (e.target === resMaskEl) resManagerClose();
        });
        dshwBodyAppend(resMaskEl);
      }
      resManagerRender();
      showEditor(resMaskEl);
    } catch (err) {}
  }
  function resManagerClose() {
    try {
      if (resMaskEl) hideEditor(resMaskEl);
    } catch (err) {}
    try {
      resStopPreview();
    } catch (err) {}
  }
  function openResManager() {
    resMaskOpen();
  }
  function resMkTag(text, built) {
    var t = document.createElement('span');
    t.className = 'dshwv-restag' + (built ? ' dshwv-restag-built' : '');
    t.textContent = text;
    return t;
  }
  function resImgRow(imgUrl, name, meta, rightEls) {
    var img = document.createElement('img');
    img.className = 'dshwv-resthum';
    img.src = imgUrl;
    img.alt = '';
    var main = document.createElement('div');
    main.className = 'dshwv-resmain';
    main.style.minWidth = '0';
    var nm = document.createElement('div');
    nm.className = 'dshwv-resnm';
    nm.textContent = name;
    nm.title = name;
    main.appendChild(nm);
    if (meta) {
      var mt = document.createElement('div');
      mt.className = 'dshwv-resmeta';
      mt.textContent = meta;
      mt.title = meta;
      main.appendChild(mt);
    }
    var row = document.createElement('div');
    row.className = 'dshwv-resrow';
    var left = document.createElement('div');
    left.className = 'dshwv-resmain';
    left.style.display = 'flex';
    left.style.alignItems = 'center';
    left.style.gap = '6px';
    left.appendChild(img);
    left.appendChild(main);
    row.appendChild(left);
    for (var i = 0; i < (rightEls || []).length; i++) row.appendChild(rightEls[i]);
    return row;
  }
  function resIconRow(iconText, name, meta, rightEls) {
    var icon = document.createElement('div');
    icon.className = 'dshwv-resicon';
    icon.textContent = iconText;
    var main = document.createElement('div');
    main.className = 'dshwv-resmain';
    main.style.minWidth = '0';
    var nm = document.createElement('div');
    nm.className = 'dshwv-resnm';
    nm.textContent = name;
    nm.title = name;
    main.appendChild(nm);
    if (meta) {
      var mt = document.createElement('div');
      mt.className = 'dshwv-resmeta';
      mt.textContent = meta;
      mt.title = meta;
      main.appendChild(mt);
    }
    var row = document.createElement('div');
    row.className = 'dshwv-resrow';
    var left = document.createElement('div');
    left.className = 'dshwv-resmain';
    left.style.display = 'flex';
    left.style.alignItems = 'center';
    left.style.gap = '6px';
    left.appendChild(icon);
    left.appendChild(main);
    row.appendChild(left);
    for (var i = 0; i < (rightEls || []).length; i++) row.appendChild(rightEls[i]);
    return row;
  }
  function resMkDel(label, disabled, fn) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'dshwv-resdel';
    b.textContent = label;
    b.disabled = !!disabled;
    if (!disabled)
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        fn();
      });
    return b;
  }
  function resMkBtn(cls, label, disabled, fn) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = cls;
    b.textContent = label;
    b.disabled = !!disabled;
    if (!disabled)
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        fn();
      });
    return b;
  }
  var resAudEl = null;
  function resStopPreview() {
    try {
      if (resAudEl) {
        resAudEl.pause();
        resAudEl = null;
      }
    } catch (err) {}
  }
  function resPlayFragment(fid) {
    try {
      if (!fid) return;
      if (resAudEl) {
        try {
          resAudEl.pause();
        } catch (err) {}
        resAudEl = null;
      }
      var a = dshwvSound('/api/pet/audio-fragment?id=' + encodeURIComponent(fid));
      try {
        a.volume = soundVol;
      } catch (err) {}
      a.onended = function () {
        resAudEl = null;
      };
      resAudEl = a;
      a.play().catch(function () {
        resAudEl = null;
      });
    } catch (err) {}
  }
  function resImportAudioFragment() {
    try {
      audioCropTarget = '__library__';
      audioCropFileInput.click();
    } catch (err) {}
  }
  function resManagerRender() {
    try {
      var card = resCardEl;
      card.innerHTML = '';
      var head = document.createElement('div');
      head.className = 'dshwv-reshead';
      var title = document.createElement('span');
      title.className = 'dshwv-restitle';
      title.id = 'dshwv-resource-title';
      title.textContent = '美术资源管理';
      var x = document.createElement('button');
      x.type = 'button';
      x.className = 'dshwv-resclose';
      x.textContent = '✕';
      x.title = '关闭';
      x.addEventListener('click', resManagerClose);
      head.appendChild(title);
      head.appendChild(x);
      card.appendChild(head);
      if (openBackground) {
        const backgroundButton = resMkBtn('dshwv-resimp dshwv-resbackground', '背景图片管理', false, () => {
          resStopPreview();
          backgroundButton.focus({preventScroll: true});
          openBackground();
        });
        backgroundButton.setAttribute('aria-haspopup', 'dialog');
        backgroundButton.setAttribute('aria-controls', 'overlay');
        card.appendChild(backgroundButton);
      }
      var wrap = document.createElement('div');
      wrap.className = 'dshwv-reswrap';
      card.appendChild(wrap);
      wrap.innerHTML = '<div class="dshwv-loading-note">加载中…</div>';
      Promise.all([
        petRequest('/api/pet/roles.json'),
        petRequest('/api/pet/bubble-imgs.json'),
        petRequest('/api/pet/audio.json'),
      ]).then(([roles, images, audio]) => {
        resRenderData(wrap, roles.roles, images.images, audio);
      }).catch(error => {
        void reportDiagnostic('ui.request_failed', error);
        wrap.textContent = '资源列表读取失败，请重新打开';
      });
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      dshwvToast('资源管理器打开失败', 'no');
    }
  }
  function resDelRole(id) {
    var r = null;
    for (var i = 0; i < roleList.length; i++)
      if (roleList[i].id === id) {
        r = roleList[i];
        break;
      }
    showConfirm('确定删除角色「' + (r ? r.name : id) + '」吗？\n若该角色正被使用,将自动回退默认小微风。', function () {
      try {
        petRequest('/api/pet/role-delete.json', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            id: id
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.roles)) {
              roleList = d.roles;
              renderRolePanel();
              if (currentRole && currentRole.id === id) applyRole('default', '小微风', IMG_URL);
              openResManager();
            }
          })
          .catch(function () {});
      } catch (err) {}
    });
  }
  function resDelBubbleImg(id) {
    var im = null;
    for (var i = 0; i < bubbleImgList.length; i++)
      if (bubbleImgList[i].id === id) {
        im = bubbleImgList[i];
        break;
      }
    showConfirm(
      '确定删除泡泡图「' + (im && im.name ? im.name : id) + '」吗？\n正在引用该图的泡泡行将无法显示。',
      function () {
        try {
          petRequest('/api/pet/bubble-img-upload.json', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json'
            },
            body: JSON.stringify({
              action: 'delete',
              id: id
            })
          })
            .then(function (d) {
              if (d && d.ok && Array.isArray(d.images)) {
                bubbleImgList = d.images;
                openResManager();
              }
            })
            .catch(function () {});
        } catch (err) {}
      }
    );
  }
  function resDelAudioGroup(id) {
    var g = null;
    for (var i = 0; i < (audioGroups || []).length; i++)
      if (audioGroups[i].id === id) {
        g = audioGroups[i];
        break;
      }
    showConfirm('确定删除音效组「' + (g && g.name ? g.name : id) + '」吗？', function () {
      try {
        petRequest('/api/pet/audio.json', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            action: 'delete-group',
            id: id
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.groups)) {
              audioGroups = d.groups;
              renderAudioGroupPanel();
              if (soundSet === id) setSoundSet('duck');
              openResManager();
            }
          })
          .catch(function () {});
      } catch (err) {}
    });
  }
  function resDelAudioFrag(id) {
    var f = null;
    for (var i = 0; i < (audioFragments || []).length; i++)
      if (audioFragments[i].id === id) {
        f = audioFragments[i];
        break;
      }
    showConfirm(
      '确定删除音频片段「' + (f && f.name ? f.name : id) + '」吗？\n引用该片段的音效组槽位会自动回退预设。',
      function () {
        try {
          petRequest('/api/pet/audio.json', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json'
            },
            body: JSON.stringify({
              action: 'delete-fragment',
              id: id
            })
          })
            .then(function (d) {
              if (d && d.ok && Array.isArray(d.fragments)) {
                audioFragments = d.fragments;
                if (Array.isArray(d.groups)) audioGroups = d.groups;
                renderAudioGroupPanel();
                openResManager();
              }
            })
            .catch(function () {});
        } catch (err) {}
      }
    );
  }
  var resFoldOpen = {
    img: false,
    audio: false
  };
  function resFoldEntry(wrap, key, labelText, summaryText, first) {
    var e = dshwvFoldEntry(wrap, labelText, {
      first: first,
      summary: summaryText,
      titleTail: '的资源',
      onRowClick: function (willOpen) {
        resFoldOpen[key] = !!willOpen;
        resStopPreview();
      }
    });
    if (resFoldOpen[key]) collapseSet(e.body, true, true);
    return e;
  }
  function resRenderData(wrap, roles, bubbleImgs, audio) {
    try {
      wrap.innerHTML = '';
      var groups = audio && Array.isArray(audio.groups) ? audio.groups : [];
      var fragsAll = audio && Array.isArray(audio.fragments) ? audio.fragments : [];
      var frags = fragsAll.filter(function (f) {
        return f && !f.preset;
      });
      var imgEnt = resFoldEntry(wrap, 'img', '图片', '角色 ' + roles.length + ' · 泡泡图 ' + bubbleImgs.length, true);
      var anyImg = false;
      roles.forEach(function (r) {
        anyImg = true;
        var isDefault = r.id === 'default';
        var tag = resMkTag(isDefault ? '默认角色' : '自定义角色', isDefault);
        imgEnt.body.appendChild(
          resImgRow(r.url, r.name || r.id, '', [
            tag,
            resMkDel('删除', isDefault, function () {
              resDelRole(r.id);
            })
          ])
        );
      });
      bubbleImgs.forEach(function (im) {
        anyImg = true;
        var tag = resMkTag(im.builtin ? '内置图' : '泡泡图', !!im.builtin);
        imgEnt.body.appendChild(
          resImgRow('/api/pet/bubble-img.png?id=' + encodeURIComponent(im.id), im.name || im.id, '', [
            tag,
            resMkDel('删除', !!im.builtin, function () {
              resDelBubbleImg(im.id);
            })
          ])
        );
      });
      if (!anyImg) {
        var empty = document.createElement('div');
        empty.className = 'dshwv-resempty';
        empty.textContent = '暂无自定义图片(角色/泡泡图)';
        imgEnt.body.appendChild(empty);
      }
      var auEnt = resFoldEntry(wrap, 'audio', '音频', '音效组 ' + groups.length + ' · 片段 ' + frags.length);
      var impRow = document.createElement('div');
      impRow.className = 'dshwv-resrow';
      var catAuBtn = resMkBtn('dshwv-resimp', '导入片段', false, resImportAudioFragment);
      catAuBtn.title = '导入并裁剪一段音频到片段库(可被音效组引用)';
      impRow.appendChild(catAuBtn);
      auEnt.body.appendChild(impRow);
      var anyAu = false;
      groups.forEach(function (g) {
        anyAu = true;
        var preset = !!g.preset;
        var tag = resMkTag(preset ? '预设组' : '自定义组', preset);
        var meta = '';
        if (!preset && g.press && g.release) meta = '按压:' + g.press + ' 松开:' + g.release;
        auEnt.body.appendChild(
          resIconRow(preset ? '🎧' : '🎵', g.name || g.id, meta, [
            tag,
            resMkBtn('dshwv-resplay', '编辑', preset, function () {
              openAudioGroupEditor(g);
            }),
            resMkDel('删除', preset, function () {
              resDelAudioGroup(g.id);
            })
          ])
        );
      });
      frags.forEach(function (f) {
        anyAu = true;
        var tag = resMkTag('音频片段', false);
        var play = resMkBtn('dshwv-resplay', '播放', false, function () {
          resPlayFragment(f.id);
        });
        play.title = '试听该音频片段';
        auEnt.body.appendChild(
          resIconRow('🎶', f.name || f.id, '', [
            tag,
            play,
            resMkDel('删除', false, function () {
              resDelAudioFrag(f.id);
            })
          ])
        );
      });
      if (!anyAu) {
        var empty2 = document.createElement('div');
        empty2.className = 'dshwv-resempty';
        empty2.textContent = '暂无自定义音频(片段/音效组)';
        auEnt.body.appendChild(empty2);
      }
    } catch (err) {}
  }
  dshwBodyAppend(rolePanel);
  var SNAP_PREVIEW = 190;
  var snapPvW = SNAP_PREVIEW;
  var snapPvH = SNAP_PREVIEW;
  var snapEdit = null;
  var snapLineDrag = null;
  var snapMask = null;
  var snapCard = null;
  var snapRadio = {};
  var snapNum = {};
  var snapNumUnit = {};
  var snapPreview = null;
  function unitOf(mode) {
    return mode === 'px' ? 'px' : '%';
  }
  function ensureSnapPx(cfg) {
    try {
      if (!(cfg.px.F >= 0)) {
        cfg.px = {...SNAP_DEFAULTS.px, F: Math.round(Math.max(1, viewport().w) / 2)};
      }
    } catch (err) {}
  }
  function snapSetVal(key, val) {
    try {
      if (!snapEdit || snapEdit.mode === 'off') return;
      var m = snapEdit.mode;
      var vp = viewport();
      var set = m === 'px' ? snapEdit.px : snapEdit.ratio;
      var clamped = clampSnapKey(m, key, val, vp);
      set[key] = Math.max(0, Math.round(clamped));
    } catch (err) {}
  }
  function snapPvSize() {
    var vp = viewport();
    var maxW = 210,
      maxH = 190,
      minSide = 56;
    var ar = Math.max(0.05, vp.w / vp.h);
    var w, h;
    if (ar * maxH <= maxW) {
      h = maxH;
      w = maxH * ar;
    } else {
      w = maxW;
      h = maxW / ar;
    }
    w = Math.round(Math.max(minSide, Math.min(maxW, w)));
    h = Math.round(Math.max(minSide, Math.min(maxH, h)));
    return {
      w: w,
      h: h
    };
  }
  function snapFrac() {
    var vp = viewport();
    var f = {
      Lf: 0,
      Tf: 0,
      Rf: 1,
      Bf: 1,
      Ff: 0.5
    };
    try {
      var m = snapEdit.mode;
      var w = Math.max(1, vp.w),
        h = Math.max(1, vp.h);
      if (m === 'ratio') {
        f.Lf = Math.min(100, Math.max(0, snapEdit.ratio.L)) / 100;
        f.Tf = Math.min(100, Math.max(0, snapEdit.ratio.T)) / 100;
        f.Rf = 1 - Math.min(100, Math.max(0, snapEdit.ratio.R)) / 100;
        f.Bf = 1 - Math.min(100, Math.max(0, snapEdit.ratio.B)) / 100;
        f.Ff = Math.min(100, Math.max(0, snapEdit.ratio.F)) / 100;
      } else if (m === 'px') {
        f.Lf = Math.min(w, Math.max(0, snapEdit.px.L)) / w;
        f.Tf = Math.min(h, Math.max(0, snapEdit.px.T)) / h;
        f.Rf = 1 - Math.min(w, Math.max(0, snapEdit.px.R)) / w;
        f.Bf = 1 - Math.min(h, Math.max(0, snapEdit.px.B)) / h;
        f.Ff = Math.min(w, Math.max(0, snapEdit.px.F)) / w;
      }
    } catch (err) {}
    return f;
  }
  function renderSnapPreview() {
    try {
      if (!snapEdit || !snapPreview) return;
      snapPreview.innerHTML = '';
      var W = snapPvW;
      var H = snapPvH;
      if (snapEdit.mode === 'off') {
        var off = document.createElement('div');
        off.className = 'dshwv-snapoff';
        off.textContent = '已关闭：无吸附、无翻转，自由摆放';
        snapPreview.appendChild(off);
        return;
      }
      var f = snapFrac();
      var Lx = Math.max(0, Math.min(W, f.Lf * W));
      var Rx = Math.max(0, Math.min(W, f.Rf * W));
      var Ty = Math.max(0, Math.min(H, f.Tf * H));
      var By = Math.max(0, Math.min(H, f.Bf * H));
      var Fx = Math.max(0, Math.min(W, f.Ff * W));
      var flipBg = document.createElement('div');
      flipBg.className = 'dshwv-snapflip';
      flipBg.style.width = Fx + 'px';
      flipBg.style.height = H + 'px';
      snapPreview.appendChild(flipBg);
      var zoneDefs = [
        {
          l: 0,
          t: 0,
          w: Lx,
          h: H,
          bg: 'rgba(59,130,246,.20)'
        },
        {
          l: Rx,
          t: 0,
          w: Math.max(0, W - Rx),
          h: H,
          bg: 'rgba(245,158,11,.18)'
        },
        {
          l: 0,
          t: 0,
          w: W,
          h: Ty,
          bg: 'rgba(16,185,129,.16)'
        },
        {
          l: 0,
          t: By,
          w: W,
          h: Math.max(0, H - By),
          bg: 'rgba(239,68,68,.14)'
        }
      ];
      var i, zd;
      for (i = 0; i < zoneDefs.length; i++) {
        zd = zoneDefs[i];
        if (zd.w < 1 || zd.h < 1) continue;
        var z = document.createElement('div');
        z.className = 'dshwv-snapzone';
        z.style.left = zd.l + 'px';
        z.style.top = zd.t + 'px';
        z.style.width = zd.w + 'px';
        z.style.height = zd.h + 'px';
        z.style.background = zd.bg;
        snapPreview.appendChild(z);
      }
      var lineDefs = [
        {
          key: 'L',
          x: Lx,
          horizontal: false,
          flip: false
        },
        {
          key: 'R',
          x: Rx,
          horizontal: false,
          flip: false
        },
        {
          key: 'T',
          y: Ty,
          horizontal: true,
          flip: false
        },
        {
          key: 'B',
          y: By,
          horizontal: true,
          flip: false
        },
        {
          key: 'F',
          x: Fx,
          horizontal: false,
          flip: true
        }
      ];
      for (i = 0; i < lineDefs.length; i++) {
        var ld = lineDefs[i];
        var p = ld.horizontal ? Math.max(0, Math.min(H, ld.y)) : Math.max(0, Math.min(W, ld.x));
        var ln = document.createElement('div');
        ln.className = 'dshwv-snapline' + (ld.flip ? ' dshwv-snapline-flip' : '');
        if (ld.horizontal) {
          ln.style.left = '0px';
          ln.style.top = p + 'px';
          ln.style.width = W + 'px';
          ln.style.height = '2px';
        } else {
          ln.style.left = p + 'px';
          ln.style.top = '0px';
          ln.style.width = '2px';
          ln.style.height = H + 'px';
        }
        snapPreview.appendChild(ln);
        var hd = document.createElement('div');
        hd.className =
          'dshwv-snaphandle' + (ld.flip ? ' dshwv-snaphandle-flip' : '') + (ld.horizontal ? ' dshwv-snaphandle-h' : '');
        hd.style.left = (ld.horizontal ? W / 2 : p) + 'px';
        hd.style.top = (ld.horizontal ? p : H / 2) + 'px';
        hd.title = ld.key === 'F' ? '翻转线（左侧为翻转区）' : '吸附区边界线（可拖动）';
        hd.addEventListener(
          'pointerdown',
          (function (key, horizontal) {
            return function (e) {
              startSnapLineDrag(e, key, horizontal);
            };
          })(ld.key, ld.horizontal)
        );
        snapPreview.appendChild(hd);
      }
    } catch (err) {}
  }
  function syncSnapInputs() {
    try {
      if (!snapEdit) return;
      var m = snapEdit.mode;
      var set = m === 'px' ? snapEdit.px : snapEdit.ratio;
      var keys = ['L', 'T', 'R', 'B', 'F'];
      var unit = unitOf(m);
      var i;
      for (i = 0; i < keys.length; i++) {
        var k = keys[i];
        snapNum[k].value = String(Math.round(set[k]));
        snapNum[k].disabled = m === 'off';
        snapNumUnit[k].textContent = unit;
      }
    } catch (err) {}
  }
  function renderSnapModes() {
    try {
      if (snapEdit && snapRadio[snapEdit.mode]) snapRadio[snapEdit.mode].checked = true;
    } catch (err) {}
  }
  function startSnapLineDrag(e, key, horizontal) {
    try {
      e.preventDefault();
      try {
        e.stopPropagation();
      } catch (err) {}
      if (!snapEdit || snapEdit.mode === 'off') return;
      var vp = viewport();
      var axis = horizontal ? vp.h : vp.w;
      var domain = snapEdit.mode === 'px' ? axis : 100;
      var set = snapEdit.mode === 'px' ? snapEdit.px : snapEdit.ratio;
      snapLineDrag = {
        key: key,
        horizontal: horizontal,
        sx: e.clientX,
        sy: e.clientY,
        factor: domain / (horizontal ? Math.max(1, snapPvH) : Math.max(1, snapPvW)),
        orig: set[key]
      };
      lifetime.listen(document, 'pointermove', onSnapLineMove, true);
      lifetime.listen(document, 'pointerup', onSnapLineUp, true);
      lifetime.listen(document, 'pointercancel', onSnapLineUp, true);
    } catch (err) {}
  }
  function onSnapLineMove(e) {
    try {
      if (!snapLineDrag) return;
      var d = snapLineDrag;
      var delta = d.horizontal ? e.clientY - d.sy : e.clientX - d.sx;
      var val;
      if (d.key === 'R' || d.key === 'B') val = d.orig - delta * d.factor;
      else val = d.orig + delta * d.factor;
      snapSetVal(d.key, val);
      renderSnapPreview();
      syncSnapInputs();
    } catch (err) {}
  }
  function onSnapLineUp() {
    try {
      snapLineDrag = null;
      document.removeEventListener('pointermove', onSnapLineMove, true);
      document.removeEventListener('pointerup', onSnapLineUp, true);
      document.removeEventListener('pointercancel', onSnapLineUp, true);
    } catch (err) {}
  }
  function onSnapNumInput(key) {
    try {
      var v = Number(snapNum[key].value);
      if (!isFinite(v)) return;
      snapSetVal(key, v);
      renderSnapPreview();
      syncSnapInputs();
    } catch (err) {}
  }
  function resetSnapEdit() {
    try {
      if (!snapEdit) return;
      var m = snapEdit.mode;
      if (m === 'ratio') snapEdit.ratio = {...SNAP_DEFAULTS.ratio};
      else if (m === 'px') snapEdit.px = {...SNAP_DEFAULTS.px, F: Math.round(Math.max(1, viewport().w) / 2)};
      renderSnapModes();
      renderSnapPreview();
      syncSnapInputs();
    } catch (err) {}
  }
  function openSnapModal() {
    try {
      closeRolePanel();
      closeAudioGroupPanel();
      var sz = snapPvSize();
      snapPvW = sz.w;
      snapPvH = sz.h;
      if (snapPreview) {
        snapPreview.style.width = snapPvW + 'px';
        snapPreview.style.height = snapPvH + 'px';
      }
      if (snapGrid) {
        snapGrid.style.gridTemplateColumns = '72px ' + snapPvW + 'px 72px';
        snapGrid.style.gridTemplateRows = '26px ' + snapPvH + 'px 26px';
      }
      snapEdit = cloneSnap(snapConfig);
      ensureSnapPx(snapEdit);
      renderSnapModes();
      renderSnapPreview();
      syncSnapInputs();
      showEditor(snapMask);
    } catch (err) {}
  }
  function closeSnapModal(apply) {
    try {
      if (apply && snapEdit) {
        snapConfig = cloneSnap(snapEdit);
        fixSnapConfig(snapConfig);
        saveSnapConfig();
        applySnapConfigNow();
      }
      snapEdit = null;
      hideEditor(snapMask);
    } catch (err) {}
  }
  function applySnapConfigNow() {
    try {
      if (snapConfig.mode === 'off') {
        state.flip = false;
        express();
        return;
      }
      snapCheck();
    } catch (err) {}
  }
  snapMask = document.createElement('div');
  snapMask.className = 'dshwv-snapmask';
  snapMask.style.display = 'none';
  snapCard = document.createElement('div');
  snapCard.className = 'dshwv-snapwin';
  var snapTitle = document.createElement('div');
  snapTitle.className = 'dshwv-snaptitle';
  snapTitle.textContent = '吸附与翻转设置';
  snapCard.appendChild(snapTitle);
  var snapModes = document.createElement('div');
  snapModes.className = 'dshwv-snapmodes';
  var snapModeDefs = [
    ['ratio', '比例吸附'],
    ['px', '绝对吸附'],
    ['off', '关闭']
  ];
  var mi;
  for (mi = 0; mi < snapModeDefs.length; mi++)
    (function (k, label) {
      var lab = document.createElement('label');
      var inp = document.createElement('input');
      inp.type = 'radio';
      inp.name = 'dshwv-snapmode';
      inp.value = k;
      inp.addEventListener('change', function () {
        if (!snapEdit) return;
        snapEdit.mode = k;
        if (k === 'px') ensureSnapPx(snapEdit);
        renderSnapModes();
        renderSnapPreview();
        syncSnapInputs();
      });
      var tx = document.createElement('span');
      tx.textContent = label;
      lab.appendChild(inp);
      lab.appendChild(tx);
      snapModes.appendChild(lab);
      snapRadio[k] = inp;
    })(snapModeDefs[mi][0], snapModeDefs[mi][1]);
  snapCard.appendChild(snapModes);
  var snapGrid = document.createElement('div');
  snapGrid.className = 'dshwv-snapgrid';
  function snapMakeNum(key, labelText) {
    var cell = document.createElement('span');
    cell.className = 'dshwv-snapcell';
    var inp = document.createElement('input');
    inp.type = 'number';
    inp.min = '0';
    inp.step = '1';
    inp.className = 'dshwv-snapnum';
    inp.title = labelText;
    inp.addEventListener('input', function () {
      onSnapNumInput(key);
    });
    inp.addEventListener('change', function () {
      onSnapNumInput(key);
    });
    var un = document.createElement('span');
    un.className = 'dshwv-snapunit';
    un.textContent = '%';
    cell.appendChild(inp);
    cell.appendChild(un);
    snapNum[key] = inp;
    snapNumUnit[key] = un;
    return cell;
  }
  snapPreview = document.createElement('div');
  snapPreview.className = 'dshwv-snappreview';
  var snapGridT = document.createElement('div');
  snapGridT.className = 'dshwv-snapcell';
  snapGridT.style.gridColumn = '2';
  snapGridT.style.gridRow = '1';
  snapGridT.appendChild(snapMakeNum('T', '上侧吸附区：距屏幕顶部的宽度'));
  var snapGridL = document.createElement('div');
  snapGridL.className = 'dshwv-snapcell';
  snapGridL.style.gridColumn = '1';
  snapGridL.style.gridRow = '2';
  snapGridL.appendChild(snapMakeNum('L', '左侧吸附区：距屏幕左边的宽度'));
  var snapGridC = document.createElement('div');
  snapGridC.style.gridColumn = '2';
  snapGridC.style.gridRow = '2';
  snapGridC.style.lineHeight = '0';
  snapGridC.appendChild(snapPreview);
  var snapGridR = document.createElement('div');
  snapGridR.className = 'dshwv-snapcell';
  snapGridR.style.gridColumn = '3';
  snapGridR.style.gridRow = '2';
  snapGridR.appendChild(snapMakeNum('R', '右侧吸附区：距屏幕右边的宽度'));
  var snapGridB = document.createElement('div');
  snapGridB.className = 'dshwv-snapcell';
  snapGridB.style.gridColumn = '2';
  snapGridB.style.gridRow = '3';
  snapGridB.appendChild(snapMakeNum('B', '下侧吸附区：距屏幕底部的宽度'));
  snapGrid.appendChild(snapGridT);
  snapGrid.appendChild(snapGridL);
  snapGrid.appendChild(snapGridC);
  snapGrid.appendChild(snapGridR);
  snapGrid.appendChild(snapGridB);
  snapCard.appendChild(snapGrid);
  var snapFlipRow = document.createElement('div');
  snapFlipRow.className = 'dshwv-snapfliprow';
  var snapFlipLabel = document.createElement('span');
  snapFlipLabel.textContent = '翻转线';
  snapFlipRow.appendChild(snapFlipLabel);
  snapFlipRow.appendChild(snapMakeNum('F', '翻转线：距屏幕左边的位置，线左侧的鲸鱼会左右翻转'));
  snapCard.appendChild(snapFlipRow);
  var snapBtns = document.createElement('div');
  snapBtns.className = 'dshwv-snapbtns';
  function snapBtn(label, cls, fn) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'dshwv-snapbtn ' + cls;
    b.textContent = label;
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      fn();
    });
    return b;
  }
  snapBtns.appendChild(
    snapBtn('取消', 'dshwv-snapbtn-no', function () {
      closeSnapModal(false);
    })
  );
  snapBtns.appendChild(snapBtn('重置', 'dshwv-snapbtn-no', resetSnapEdit));
  snapBtns.appendChild(
    snapBtn('确认', 'dshwv-snapbtn-ok', function () {
      closeSnapModal(true);
    })
  );
  snapCard.appendChild(snapBtns);
  snapMask.appendChild(snapCard);
  dshwBodyAppend(snapMask);
  var bubbleMask = null;
  var bubbleEditItems = [];
  var bubbleMoreListEl = null;
  var bubbleFirstChipEl = null;
  var BUBBLE_KIND_LABEL = {
    normal: '游戏时钟',
    random: '随机语句',
    custom: '自定义内容'
  };
  var BUBBLE_DEFAULT_ITEMS = bubbleDefaultQueue();
  function bubbleKindLabel(kind) {
    return BUBBLE_KIND_LABEL[kind === 'random' ? 'random' : kind === 'custom' ? 'custom' : 'normal'];
  }
  function bubbleDefaultModules(kind) {
    if (kind === 'random') return bubbleDefaultSecondModules();
    if (kind === 'normal') return bubbleDefaultFirstModules();
    return [
      {
        type: 'text',
        text: '新内容',
        size: 6
      }
    ];
  }
  function bubbleModuleSummary(m) {
    m = m || {};
    if (m.type === 'image') return '图片/动图';
    if (m.type === 'randimg') return '随机图片' + (m.imgs && m.imgs.length ? '(' + m.imgs.length + '张)' : '(空)');
    if (m.type === 'random') return '随机语句' + (m.lines && m.lines.length ? '(' + m.lines.length + '条)' : '(空)');
    if (m.type === 'link') return '超链接: ' + (String(m.text || '').slice(0, 14) || '打开链接');
    return '文本: ' + String(m.text || '').slice(0, 14);
  }
  function bubbleModuleListLabel(m) {
    m = m || {};
    if (m.type === 'text') return '文本: ' + (String(m.text || '').slice(0, 24) || '(空)');
    if (m.type === 'link') return '超链接: ' + (String(m.text || '').slice(0, 24) || '打开链接');
    if (m.type === 'random') return m.name || '随机语句';
    if (m.type === 'image') return '图片/动图';
    if (m.type === 'randimg') return '随机图片' + (m.imgs && m.imgs.length ? '(' + m.imgs.length + '张)' : '(空)');
    return '模块';
  }
  function bubbleEditEnsureModules(item) {
    if (Array.isArray(item.modules)) return;
    if (item.kind === 'custom') {
      item.modules = [];
      return;
    }
    item.modules = bubbleDefaultModules(item.kind);
  }
  function bubbleRowLabel(it) {
    if (it.modules && it.modules.length) return bubbleKindLabel('custom') + ' · ' + it.modules.length + '个模块';
    return bubbleKindLabel(it.kind);
  }
  function bubbleIsChoice(step) {
    return !!(step && step.kind === 'choice');
  }
  function bubbleChoiceOptions(step) {
    return step && step.kind === 'choice' && Array.isArray(step.options) ? step.options : [];
  }
  function bubbleChoiceWeight(o) {
    return Math.max(1, Math.round(Number(o && o.w) || 1));
  }
  function bubbleSingleFromItem(itm) {
    return {
      kind: 'custom',
      modules: itm && Array.isArray(itm.modules) ? itm.modules : []
    };
  }
  function frameFieldsOf(obj) {
    var out = {};
    try {
      if (obj && typeof obj.frameId === 'string' && obj.frameId) out.frameId = obj.frameId;
      if (obj && obj.frameOverride && typeof obj.frameOverride === 'object') out.frameOverride = obj.frameOverride;
    } catch (err) {}
    return out;
  }
  function bubbleStepToBubble(step) {
    if (bubbleIsChoice(step)) {
      var o0 = bubbleChoiceOptions(step)[0];
      step = o0 ? o0.item : null;
    }
    var mods =
      step && Array.isArray(step.modules)
        ? step.modules
        : bubbleDefaultModules(step && step.kind === 'random' ? 'random' : 'normal');
    return {
      kind: 'custom',
      modules: JSON.parse(JSON.stringify(mods))
    };
  }
  function renderBubbleFirst() {
    bubbleFirstChipEl.textContent = '游戏时钟与逻辑帧';
    bubbleFirstChipEl.title = '首次点击显示微风的工具包游戏时钟与逻辑帧';
  }
  var lastTouchAt = 0;
  lifetime.listen(document, 
    'pointerdown',
    function (e) {
      try {
        if (e && e.pointerType === 'touch') lastTouchAt = Date.now();
      } catch (err) {}
    },
    true
  );
  function bubbleNativeDragBlocked() {
    return lastTouchAt > 0 && Date.now() - lastTouchAt < 1500;
  }
  lifetime.listen(document, 
    'dragstart',
    function (e) {
      try {
        if (!bubbleNativeDragBlocked()) return;
        var t = e.target;
        if (!t || !t.closest || !t.closest('[class*="dshwv-"]')) return;
        e.preventDefault();
      } catch (err) {}
    },
    true
  );
  var rowDragSuppressAt = 0;
  lifetime.listen(document, 
    'click',
    function (e) {
      try {
        if (Date.now() >= rowDragSuppressAt) return;
        if (!bubbleMoreListEl || !e.target || !e.target.closest) return;
        if (!e.target.closest('.dshwv-bubrow') || !bubbleMoreListEl.contains(e.target)) return;
        e.preventDefault();
        e.stopPropagation();
      } catch (err) {}
    },
    true
  );
  function renderBubbleMore() {
    bubbleMoreListEl.innerHTML = '';
    for (var i = 1; i < bubbleEditItems.length; i++)
      (function (idx) {
        var step = bubbleEditItems[idx];
        var isChoice = bubbleIsChoice(step);
        var row = document.createElement('div');
        row.className = 'dshwv-bubrow dshwv-bubrow-drag';
        row.draggable = !isChoice;
        row.setAttribute('data-i', String(idx));
        row.addEventListener('dragstart', function (e) {
          if (bubbleNativeDragBlocked()) {
            try {
              e.preventDefault();
            } catch (err) {}
            return;
          }
          if (bubbleIsChoice(bubbleEditItems[idx])) return;
          try {
            e.dataTransfer.setData('text/plain', 'row:' + idx);
          } catch (err) {}
          bubbleMainDragIdx = idx;
          bubbleMainDragSide = -1;
          bubbleDropZone = '';
        });
        row.addEventListener('dragover', function (e) {
          try {
            e.preventDefault();
          } catch (err) {}
          try {
            e.dataTransfer.dropEffect = 'move';
          } catch (err) {}
          if (bubbleMainDragIdx === idx && bubbleMainDragSide < 0) {
            bubbleDropZone = '';
            row.style.boxShadow = '';
            return;
          }
          var zone = bubbleRowZone(row, e);
          if (bubbleMainDragSide >= 0 && (zone === 'pairL' || zone === 'pairR')) zone = '';
          bubbleDropZone = zone;
          row.style.boxShadow = bubbleDropShadow(zone);
        });
        row.addEventListener('dragleave', function () {
          bubbleDropZone = '';
          row.style.boxShadow = '';
        });
        row.addEventListener('drop', function (e) {
          try {
            e.preventDefault();
          } catch (err) {}
          bubbleDropApply(idx, e);
        });
        var handle = document.createElement('span');
        handle.className = 'dshwv-bubdrag';
        handle.textContent = '⠿';
        if (isChoice) {
          handle.draggable = true;
          handle.title = '按住拖动整行排序(并列的 A/B 一起移动)';
          handle.addEventListener('dragstart', function (e) {
            if (bubbleNativeDragBlocked()) {
              try {
                e.preventDefault();
              } catch (err) {}
              return;
            }
            try {
              e.dataTransfer.setData('text/plain', 'row:' + idx);
            } catch (err) {}
            bubbleMainDragIdx = idx;
            bubbleMainDragSide = -1;
            bubbleDropZone = '';
          });
        } else handle.title = '拖动排序;拖到某行左/右边缘可与其并列';
        row.appendChild(handle);
        if (isChoice) bubbleChoiceRowUI(row, step, idx);
        else {
          var chip = document.createElement('button');
          chip.type = 'button';
          chip.className = 'dshwv-bubchip dshwv-bubchip-btn';
          chip.textContent = '第' + (idx + 1) + '次点击 · 编辑内容';
          chip.title = '点击编辑该泡泡的内容模块(' + bubbleRowLabel(step) + ');把另一行拖到本行左/右边缘可并列';
          chip.addEventListener('click', function (e) {
            e.stopPropagation();
            openBubbleItem(idx, -1);
          });
          row.appendChild(chip);
          var del = document.createElement('button');
          del.type = 'button';
          del.className = 'dshwv-bubmini';
          del.textContent = '✕';
          del.title = '删除该次点击';
          del.addEventListener('click', function () {
            bubbleDelMore(idx);
          });
          row.appendChild(del);
        }
        bubbleMoreListEl.appendChild(row);
      })(i);
  }
  function bubbleRowZone(rowEl, ev) {
    try {
      var r = rowEl.getBoundingClientRect();
      if (!r || !r.width) return '';
      var x = ev.clientX - r.left;
      if (x < r.width * 0.22) return 'pairL';
      if (x > r.width * 0.78) return 'pairR';
      return ev.clientY - r.top < r.height / 2 ? 'before' : 'after';
    } catch (err) {
      return '';
    }
  }
  function bubbleDropShadow(zone) {
    if (zone === 'before') return '0 -3px 0 #503735';
    if (zone === 'after') return '0 3px 0 #503735';
    if (zone === 'pairL') return 'inset 3px 0 0 #503735';
    if (zone === 'pairR') return 'inset -3px 0 0 #503735';
    return '';
  }
  function bubbleDropApply(to, ev) {
    try {
      var from = bubbleMainDragIdx;
      var side = bubbleMainDragSide;
      bubbleMainDragIdx = null;
      bubbleMainDragSide = -1;
      var zone = bubbleDropZone || '';
      bubbleDropZone = '';
      var arr = bubbleEditItems;
      if (from === null || from === void 0 || from < 1 || to < 1 || from >= arr.length || to >= arr.length) return;
      if (side >= 0) {
        if (zone !== 'before' && zone !== 'after') return;
        bubbleSideSplitDrop(from, side, to, zone);
        return;
      }
      if (from === to) return;
      if (zone === 'pairL' || zone === 'pairR') {
        bubblePairDrop(from, to, zone);
        return;
      }
      var target = arr[to];
      var removed = arr.splice(from, 1)[0];
      var ti = arr.indexOf(target);
      if (ti < 0) ti = arr.length - 1;
      var insertAt = zone === 'after' ? ti + 1 : ti;
      arr.splice(Math.max(1, Math.min(insertAt, arr.length)), 0, removed);
      renderBubbleMore();
    } catch (err) {}
  }
  function bubbleSideSplitDrop(from, side, to, zone) {
    try {
      var arr = bubbleEditItems;
      var step = arr[from];
      if (!bubbleIsChoice(step)) return;
      var opts = bubbleChoiceOptions(step);
      if (side < 0 || side >= opts.length) return;
      var movedItem = opts[side].item || {};
      var movedStep = bubbleSingleFromItem(movedItem);
      var rest = [];
      for (var i = 0; i < opts.length; i++) if (i !== side) rest.push(opts[i]);
      if (from === to) {
        if (!rest.length) return;
        arr.splice(from, 1, bubbleSingleFromItem(rest[0].item));
        arr.splice(zone === 'before' ? from : from + 1, 0, movedStep);
        renderBubbleMore();
        return;
      }
      var target = arr[to];
      if (rest.length === 1) arr.splice(from, 1, bubbleSingleFromItem(rest[0].item));
      else arr.splice(from, 1);
      var ti = arr.indexOf(target);
      if (ti < 0) ti = arr.length - 1;
      var insertAt = zone === 'after' ? ti + 1 : ti;
      arr.splice(Math.max(1, Math.min(insertAt, arr.length)), 0, movedStep);
      renderBubbleMore();
    } catch (err) {}
  }
  function bubblePairDrop(from, to, zone) {
    try {
      var arr = bubbleEditItems;
      var src = arr[from];
      var dst = arr[to];
      if (!src || !dst) return;
      if (bubbleIsChoice(src)) return;
      var srcBubble = bubbleStepToBubble(src);
      if (bubbleIsChoice(dst)) {
        var sideIdx = zone === 'pairL' ? 0 : 1;
        showConfirm('用拖入的泡泡替换该并列对中 ' + (sideIdx === 0 ? 'A(左)' : 'B(右)') + ' 泡的内容?', function () {
          var d2 = arr[to];
          if (!d2 || !bubbleIsChoice(d2)) return;
          var opts2 = bubbleChoiceOptions(d2);
          if (!opts2.length) return;
          var oi3 = sideIdx < opts2.length ? sideIdx : 0;
          opts2[oi3].item = srcBubble;
          arr.splice(from, 1);
          renderBubbleMore();
        });
        return;
      }
      var dstBubble = bubbleStepToBubble(dst);
      var options =
        zone === 'pairL'
          ? [
              {
                w: 1,
                item: srcBubble
              },
              {
                w: 1,
                item: dstBubble
              }
            ]
          : [
              {
                w: 1,
                item: dstBubble
              },
              {
                w: 1,
                item: srcBubble
              }
            ];
      var choiceStep = {
        kind: 'choice',
        options: options
      };
      arr.splice(Math.max(from, to), 1);
      arr.splice(Math.min(from, to), 1);
      var insertAt = from < to ? to - 1 : to;
      arr.splice(Math.max(1, Math.min(insertAt, arr.length)), 0, choiceStep);
      renderBubbleMore();
    } catch (err) {}
  }
  function bubbleChoiceRowUI(row, step, idx) {
    var wrap = document.createElement('div');
    wrap.className = 'dshwv-choicerow';
    var opts = bubbleChoiceOptions(step);
    for (var s = 0; s < opts.length && s < 2; s++) {
      (function (si) {
        var opt = opts[si];
        var grp = document.createElement('div');
        grp.className = 'dshwv-choicegrp';
        var chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'dshwv-bubchip dshwv-bubchip-btn dshwv-choicechip';
        chip.textContent = (si === 0 ? 'A' : 'B') + ' · 编辑内容';
        chip.title = '点击编辑该泡(' + bubbleRowLabel(opt.item) + ');按住拖动可把该泡拆出到其他位置';
        chip.draggable = true;
        chip.addEventListener('dragstart', function (e) {
          if (bubbleNativeDragBlocked()) {
            try {
              e.preventDefault();
            } catch (err) {}
            return;
          }
          e.stopPropagation();
          try {
            e.dataTransfer.setData('text/plain', 'side:' + idx + ':' + si);
          } catch (err) {}
          bubbleMainDragIdx = idx;
          bubbleMainDragSide = si;
          bubbleDropZone = '';
        });
        chip.addEventListener('click', function (e) {
          e.stopPropagation();
          openBubbleItem(idx, si);
        });
        grp.appendChild(chip);
        var num = document.createElement('input');
        num.type = 'text';
        num.inputMode = 'numeric';
        num.maxLength = 2;
        num.className = 'dshwv-winput';
        num.value = String(bubbleChoiceWeight(opt));
        num.title = (si === 0 ? 'A' : 'B') + ' 泡出现权重(直接输入数字,1~99,默认1:1)';
        num.addEventListener('change', function () {
          var w = bubbleChoiceWeight({
            w: num.value
          });
          opt.w = w;
          num.value = String(w);
        });
        grp.appendChild(num);
        wrap.appendChild(grp);
      })(s);
      if (s === 0) {
        var split = document.createElement('button');
        split.type = 'button';
        split.className = 'dshwv-splitbtn';
        split.title = '点击拆开:恢复为两个独立泡泡(拆开后每行才显示 ✕ 删除)';
        var sp = document.createElement('span');
        split.appendChild(sp);
        split.addEventListener('click', function () {
          bubbleUnpairStep(idx);
        });
        wrap.appendChild(split);
      }
    }
    row.appendChild(wrap);
  }
  function bubbleDropToEnd() {
    try {
      var from = bubbleMainDragIdx;
      var side = bubbleMainDragSide;
      bubbleMainDragIdx = null;
      bubbleMainDragSide = -1;
      bubbleDropZone = '';
      var arr = bubbleEditItems;
      if (from === null || from === void 0 || from < 1 || from >= arr.length) return;
      if (side >= 0) {
        var step = arr[from];
        if (!bubbleIsChoice(step)) return;
        var opts = bubbleChoiceOptions(step);
        if (side >= opts.length) return;
        var movedItem = opts[side].item || {};
        var rest = [];
        for (var i = 0; i < opts.length; i++) if (i !== side) rest.push(opts[i]);
        if (rest.length === 1) arr.splice(from, 1, bubbleSingleFromItem(rest[0].item));
        else if (rest.length >= 2) step.options = rest;
        else arr.splice(from, 1);
        arr.push(bubbleSingleFromItem(movedItem));
        renderBubbleMore();
        return;
      }
      if (arr.length <= 1) return;
      var removed = arr.splice(from, 1)[0];
      arr.push(removed);
      renderBubbleMore();
    } catch (err) {}
  }
  var ROW_TOUCH_HOLD_MS = 400;
  var ROW_TOUCH_SLOP = 8;
  var ROW_TOUCH_PAIR_BAND = 0.24;
  var rowTouchArm = null;
  var rowTouchDrag = null;
  function rowTouchRowOf(target) {
    try {
      if (!target || !target.closest || !bubbleMoreListEl) return null;
      var row = target.closest('.dshwv-bubrow');
      if (!row || !bubbleMoreListEl.contains(row)) return null;
      return row;
    } catch (err) {
      return null;
    }
  }
  function rowTouchSetDraggable(row, idx, on) {
    try {
      if (!row) return;
      var isChoice = bubbleIsChoice(bubbleEditItems[idx]);
      row.draggable = !!(on && !isChoice);
      var h = row.querySelector('.dshwv-bubdrag');
      if (h) h.draggable = !!(on && isChoice);
      var cs = row.querySelectorAll('.dshwv-choicechip');
      for (var i = 0; i < cs.length; i++) cs[i].draggable = !!on;
    } catch (err) {}
  }
  function rowTouchClearHighlight() {
    try {
      var rows = [].slice.call(bubbleMoreListEl.children);
      for (var i = 0; i < rows.length; i++) rows[i].style.boxShadow = '';
    } catch (err) {}
  }
  function rowTouchArmCancel() {
    if (rowTouchArm && rowTouchArm.timer) clearTimeout(rowTouchArm.timer);
    rowTouchArm = null;
  }
  function rowTouchDetach() {
    try {
      document.removeEventListener('touchmove', rowTouchMove, true);
      document.removeEventListener('touchend', rowTouchEnd, true);
      document.removeEventListener('touchcancel', rowTouchEnd, true);
    } catch (err) {}
  }
  function rowTouchEnter() {
    var a = rowTouchArm;
    if (!a) return;
    rowTouchArm = null;
    rowTouchDrag = {
      row: a.row,
      idx: a.idx,
      y0: a.y,
      dy: 0,
      to: a.idx,
      zone: 'after'
    };
    rowDragSuppressAt = Date.now() + 700;
    try {
      a.row.classList.add('dshwv-row-dragging');
      if (navigator && navigator.vibrate) navigator.vibrate(10);
    } catch (err) {}
  }
  function rowTouchStart(e) {
    try {
      if (rowTouchDrag || rowTouchArm) return;
      if (!e.touches || e.touches.length !== 1) return;
      var row = rowTouchRowOf(e.target);
      if (!row) return;
      var idx = parseInt(row.getAttribute('data-i'), 10);
      if (!(idx >= 1)) return;
      rowTouchSetDraggable(row, idx, false);
      var t = e.touches[0];
      rowTouchArm = {
        row: row,
        idx: idx,
        x: t.clientX,
        y: t.clientY,
        timer: setTimeout(rowTouchEnter, ROW_TOUCH_HOLD_MS)
      };
      lifetime.listen(document, 'touchmove', rowTouchMove, {
        capture: true,
        passive: false
      });
      lifetime.listen(document, 'touchend', rowTouchEnd, true);
      lifetime.listen(document, 'touchcancel', rowTouchEnd, true);
    } catch (err) {}
  }
  function rowTouchMove(e) {
    try {
      var t = e.touches && e.touches[0];
      if (!t) return;
      if (rowTouchArm) {
        var dx = t.clientX - rowTouchArm.x;
        var dy = t.clientY - rowTouchArm.y;
        if (dx * dx + dy * dy > ROW_TOUCH_SLOP * ROW_TOUCH_SLOP) rowTouchArmCancel();
        return;
      }
      if (!rowTouchDrag) return;
      if (e.touches.length > 1) {
        rowTouchFinish(false);
        return;
      }
      try {
        e.preventDefault();
      } catch (err) {}
      rowTouchDrag.dy = t.clientY - rowTouchDrag.y0;
      rowTouchDrag.row.style.transform = 'translateY(' + rowTouchDrag.dy + 'px)';
      var rows = [].slice.call(bubbleMoreListEl.children);
      var to = rowTouchDrag.idx;
      var zone = 'after';
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        if (r === rowTouchDrag.row) continue;
        var rr = r.getBoundingClientRect();
        var ri = parseInt(r.getAttribute('data-i'), 10);
        if (t.clientY >= rr.top && t.clientY <= rr.bottom && rr.width > 0) {
          var xRel = (t.clientX - rr.left) / rr.width;
          if (xRel < ROW_TOUCH_PAIR_BAND) {
            to = ri;
            zone = 'pairL';
          } else if (xRel > 1 - ROW_TOUCH_PAIR_BAND) {
            to = ri;
            zone = 'pairR';
          } else {
            to = ri;
            zone = t.clientY < rr.top + rr.height / 2 ? 'before' : 'after';
          }
          break;
        }
        if (t.clientY < rr.top + rr.height / 2) {
          to = ri;
          zone = 'before';
          break;
        }
        to = ri;
        zone = 'after';
      }
      rowTouchDrag.to = to;
      rowTouchDrag.zone = zone;
      rowTouchClearHighlight();
      for (var j = 0; j < rows.length; j++)
        if (rows[j] !== rowTouchDrag.row && parseInt(rows[j].getAttribute('data-i'), 10) === to) {
          rows[j].style.boxShadow = bubbleDropShadow(zone);
          break;
        }
    } catch (err) {}
  }
  function rowTouchFinish(apply) {
    var d = rowTouchDrag;
    rowTouchDrag = null;
    rowTouchArmCancel();
    rowTouchDetach();
    if (!d) return;
    rowDragSuppressAt = Date.now() + 700;
    try {
      d.row.classList.remove('dshwv-row-dragging');
      d.row.style.transform = '';
      rowTouchClearHighlight();
      if (d.to === d.idx) rowTouchSetDraggable(d.row, d.idx, true);
    } catch (err) {}
    if (!apply || d.to === d.idx) return;
    bubbleMainDragIdx = d.idx;
    bubbleMainDragSide = -1;
    bubbleDropZone =
      d.zone === 'before' || d.zone === 'after' || d.zone === 'pairL' || d.zone === 'pairR' ? d.zone : 'after';
    bubbleDropApply(d.to);
  }
  function rowTouchEnd(e) {
    try {
      if (e && e.touches && e.touches.length > 0) return;
    } catch (err) {}
    rowTouchFinish(true);
  }
  lifetime.listen(document, 'touchstart', rowTouchStart, {
    passive: true
  });
  function bubbleUnpairStep(idx) {
    try {
      var arr = bubbleEditItems;
      var step = arr[idx];
      if (!bubbleIsChoice(step)) return;
      var items = bubbleChoiceOptions(step).map(function (o) {
        return bubbleStepToBubble(o.item);
      });
      if (!items.length) return;
      arr.splice(idx, 1);
      for (var i2 = items.length - 1; i2 >= 0; i2--) arr.splice(idx, 0, items[i2]);
      renderBubbleMore();
    } catch (err) {}
  }
  var bubbleMainDragIdx = null;
  var bubbleMainDragSide = -1;
  var bubbleDropZone = '';
  function renderBubbleEditor() {
    if (!bubbleEditItems.length)
      bubbleEditItems = [
        {
          kind: 'normal'
        }
      ];
    renderBubbleFirst();
    renderBubbleMore();
  }
  function bubbleDelMore(idx) {
    if (bubbleEditItems.length <= 1) return;
    bubbleEditItems.splice(idx, 1);
    renderBubbleMore();
  }
  function bubbleAddMore() {
    bubbleEditItems.push({
      kind: 'custom',
      modules: []
    });
    renderBubbleMore();
  }
  var bubbleEditorSnap = null;
  function bubbleEditorDirty() {
    try {
      if (bubbleEditorSnap === null) return true;
      return bubbleEditorSnap !== JSON.stringify([bubbleEditItems, bubbleLib, bubbleTapAdvChk.checked, framesNow()]);
    } catch (err) {
      return true;
    }
  }
  async function openBubbleEditor() {
    if (await loadBubbleCfg()) openBubbleEditorWithCache();
  }
  function openBubbleEditorWithCache() {
    try {
      closeRolePanel();
      closeAudioGroupPanel();
      bubbleLib =
        bubbleCfg && bubbleCfg.lib && Array.isArray(bubbleCfg.lib) ? JSON.parse(JSON.stringify(bubbleCfg.lib)) : [];
      bubbleTapAdvChk.checked = bubbleTapAdvance === true;
      var list = [];
      if (bubbleCfg && Array.isArray(bubbleCfg.items) && bubbleCfg.items.length) list = bubbleCfg.items.slice();
      else list = bubbleDefaultQueue();
      bubbleEditItems = [];
      for (var k = 0; k < list.length; k++) {
        var src = list[k];
        if (src && src.kind === 'choice' && Array.isArray(src.options)) {
          var opts = [];
          for (var oi = 0; oi < src.options.length && oi < 2; oi++) {
            var oi2 = src.options[oi] || {};
            var srcItem = oi2.item || {};
            var srcMods = Array.isArray(srcItem.modules)
              ? JSON.parse(JSON.stringify(srcItem.modules))
              : srcItem.kind === 'random'
                ? bubbleDefaultSecondModules()
                : [];
            var oiFrame = Object.assign({}, frameFieldsOf(oi2), frameFieldsOf(srcItem));
            opts.push(
              Object.assign(
                {
                  w: bubbleChoiceWeight(oi2),
                  item: Object.assign(
                    {
                      kind: 'custom',
                      modules: srcMods
                    },
                    oiFrame
                  )
                },
                oiFrame
              )
            );
          }
          if (opts.length === 1) {
            bubbleEditItems.push(
              Object.assign(bubbleSingleFromItem(opts[0].item), frameFieldsOf(opts[0]), frameFieldsOf(opts[0].item))
            );
            continue;
          }
          if (opts.length >= 2) {
            bubbleEditItems.push(
              Object.assign(
                {
                  kind: 'choice',
                  options: opts
                },
                frameFieldsOf(src)
              )
            );
            continue;
          }
        }
        bubbleEditItems.push(
          Object.assign(
            {
              kind: src.kind === 'random' ? 'random' : src.kind === 'custom' ? 'custom' : 'normal',
              modules: src.modules ? JSON.parse(JSON.stringify(src.modules)) : void 0
            },
            frameFieldsOf(src)
          )
        );
      }
      bubbleEditorSnap = JSON.stringify([bubbleEditItems, bubbleLib, bubbleTapAdvChk.checked, framesNow()]);
      renderBubbleEditor();
      try {
        frameLibToggle(false);
        frameLibRefresh();
      } catch (err) {}
      showEditor(bubbleMask);
    } catch (err) {}
  }
  function bubbleEditorRestoreFrames() {
    try {
      if (!bubbleEditorSnap) return false;
      var arr = JSON.parse(bubbleEditorSnap);
      var snapFrames = arr ? arr[3] : null;
      if (!snapFrames || !Array.isArray(snapFrames.frames)) return false;
      bubbleFrames = framesNorm(JSON.parse(JSON.stringify(snapFrames.frames)), snapFrames.defaultFrameId);
      try {
        frameMenuCloseAll();
      } catch (err) {}
      try {
        frameLibRefresh();
      } catch (err) {}
      try {
        frameInvalidateApplied();
      } catch (err) {}
      try {
        frameReapplyCurrent();
      } catch (err) {}
      return true;
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      dshwvToast('气泡编辑器打开失败', 'no');
      return false;
    }
  }
  function closeBubbleEditor() {
    hideEditor(bubbleMask);
    bubbleEditorSnap = null;
    try {
      frameMenuCloseAll();
    } catch (err) {}
  }
  function bubbleEditorReset() {
    showConfirm('恢复默认的游戏时钟和随机语句？', function () {
      bubbleEditItems = bubbleDefaultQueue();
      renderBubbleEditor();
    });
  }
  function bubbleEditorSave() {
    try {
      var doSave = function () {
        var items = [];
        for (var i = 0; i < bubbleEditItems.length; i++) items.push(bubbleStepToSaved(bubbleEditItems[i]));
        var scrubbed = framesScrubDanglingRefs(items);
        var tapAdv = bubbleTapAdvChk.checked === true;
        var payload = {
          v: 1,
          items: items,
          presetVersion: 2,
          lib: bubbleLib,
          tapAdvance: tapAdv
        };
        try {
          if (framesShouldPersist()) {
            var fnow = framesNow();
            payload.frames = JSON.parse(JSON.stringify(fnow.frames));
            payload.defaultFrameId = fnow.defaultFrameId;
          }
        } catch (err) {
          void reportDiagnostic('ui.action_failed', err);
          dshwvToast('泡泡框设置未保存，请重试', 'no');
          return;
        }
        saveBubbleCfg(payload, function (ok) {
          if (ok !== false) {
            bubbleTapAdvance = tapAdv;
            closeBubbleEditor();
            if (scrubbed > 0)
              try {
                dshwvToast('有 ' + scrubbed + ' 处泡泡原本用的框已删除，已改回保底框', 'ok', 2600);
              } catch (err) {}
          }
        });
      };
      if (bubbleEditorDirty()) showConfirm('保存当前点击序列?(未逐泡编辑过的行将按默认内容保存,保存后即生效)', doSave);
      else doSave();
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      dshwvToast('气泡序列未保存，请重试', 'no');
    }
  }
  function bubbleStepToSaved(step) {
    var frameExtra = {};
    try {
      if (step && typeof step.frameId === 'string' && step.frameId) frameExtra.frameId = step.frameId;
      if (step && step.frameOverride && typeof step.frameOverride === 'object')
        frameExtra.frameOverride = step.frameOverride;
    } catch (err) {}
    if (bubbleIsChoice(step)) {
      var opts = bubbleChoiceOptions(step).map(function (o) {
        var itm = (o && o.item) || {};
        var mods = Array.isArray(itm.modules)
          ? itm.modules
          : bubbleDefaultModules(itm.kind === 'random' ? 'random' : 'normal');
        bubbleRowsCanon(mods);
        var sideExtra = {};
        try {
          if (o && typeof o.frameId === 'string' && o.frameId) sideExtra.frameId = o.frameId;
          if (o && o.frameOverride && typeof o.frameOverride === 'object') sideExtra.frameOverride = o.frameOverride;
          if (o && o.item && typeof o.item.frameId === 'string' && o.item.frameId) sideExtra.frameId = o.item.frameId;
          if (o && o.item && o.item.frameOverride && typeof o.item.frameOverride === 'object')
            sideExtra.frameOverride = o.item.frameOverride;
        } catch (err) {}
        var saved = {
          w: bubbleChoiceWeight(o),
          item: Object.assign(
            {
              kind: 'custom',
              modules: mods
            },
            sideExtra
          )
        };
        return saved;
      });
      return Object.assign(
        {
          kind: 'choice',
          options: opts
        },
        frameExtra
      );
    }
    var mods = Array.isArray(step.modules) ? step.modules : bubbleDefaultModules(step.kind);
    bubbleRowsCanon(mods);
    return Object.assign(
      {
        kind: 'custom',
        modules: mods
      },
      frameExtra
    );
  }
  var bubbleItemMask = null;
  var bubbleEditItemIdx = -1;
  var bubbleEditSide = -1;
  var bubbleItemSnap = null;
  var bubbleItemTitleEl = null;
  var bubbleItemSideEl = null;
  var bubblePalEl = null;
  var bubblePvEl = null;
  function bubbleEditTarget() {
    var step = bubbleEditItems[bubbleEditItemIdx];
    if (!step) return null;
    if (bubbleIsChoice(step)) {
      var o = bubbleChoiceOptions(step)[bubbleEditSide === 0 || bubbleEditSide === 1 ? bubbleEditSide : 0];
      return o ? o.item : null;
    }
    return step;
  }
  function bubbleEditStepLabel(step, idx) {
    var base = '第' + (idx + 1) + '次点击';
    if (bubbleIsChoice(step)) return base + ' · ' + (bubbleEditSide === 1 ? 'B泡' : 'A泡');
    return base;
  }
  function openBubbleItem(idx, side) {
    try {
      whaleZClean();
      var step = bubbleEditItems[idx];
      if (!step) return;
      bubbleEditItemIdx = idx;
      if (!bubbleIsChoice(step)) bubbleEditSide = -1;
      else {
        var want = side === 0 || side === 1 ? side : 0;
        if (!bubbleChoiceOptions(step)[want]) want = 0;
        bubbleEditSide = want;
      }
      bubbleItemSnap = JSON.parse(JSON.stringify(step));
      var it = bubbleEditTarget();
      if (!it) return;
      bubbleEditEnsureModules(it);
      bubbleRowsCanon(it.modules);
      bubbleItemTitleEl.textContent = '编辑 ' + bubbleEditStepLabel(step, idx) + '内容(可拖动下方模块入框)';
      renderBubbleItemSideSwitch(step);
      showEditor(bubbleItemMask);
      renderBubblePal();
      renderBubblePv();
      try {
        frameStepToggle(false);
        frameStepRefresh();
      } catch (err) {}
    } catch (err) {}
  }
  function renderBubbleItemSideSwitch(step) {
    if (!bubbleItemSideEl) return;
    bubbleItemSideEl.innerHTML = '';
    if (!bubbleIsChoice(step)) {
      bubbleItemSideEl.style.display = 'none';
      return;
    }
    bubbleItemSideEl.style.display = '';
    var opts = bubbleChoiceOptions(step);
    for (var s = 0; s < opts.length && s < 2; s++)
      (function (si) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'dshwv-bubchip dshwv-bubchip-btn' + (si === bubbleEditSide ? ' dshwv-bubchip-cur' : '');
        b.textContent = (si === 0 ? 'A' : 'B') + ' 泡(权重 ' + bubbleChoiceWeight(opts[si]) + ')';
        b.title = '切换到编辑 ' + (si === 0 ? 'A' : 'B') + ' 泡';
        b.addEventListener('click', function (e) {
          e.stopPropagation();
          openBubbleItem(bubbleEditItemIdx, si);
        });
        bubbleItemSideEl.appendChild(b);
      })(s);
  }
  function closeBubbleItem() {
    hideEditor(bubbleItemMask);
    bubbleEditItemIdx = -1;
    bubbleEditSide = -1;
    if (bubbleItemSideEl) bubbleItemSideEl.innerHTML = '';
    try {
      frameMenuCloseAll();
    } catch (err) {}
  }
  var qeditEl = null;
  var qeditCtx = null;
  var QC_SCHEMES = [
    ['macaron', '马卡龙'],
    ['candy', '糖果'],
    ['rouge', '酒红'],
    ['bamboo', '翠青'],
    ['aurora', '极光幻彩'],
    ['deepsea', '深海蓝调'],
    ['sunset', '落日熔金'],
    ['forest', '森林秘语'],
    ['champagne', '香槟鎏金'],
    ['lavender', '薰衣草梦境'],
    ['mint', '薄荷汽水'],
    ['lava', '岩浆熔岩'],
    ['galaxy', '银河星紫'],
    ['ink', '墨韵黑白'],
    ['indigo', '靛蓝夜曲'],
    ['blaze', '火红烈焰'],
    ['amber', '警示橙黄']
  ];
  function qeditEnsure() {
    if (qeditEl) return qeditEl;
    qeditEl = document.createElement('div');
    qeditEl.className = 'dshwv-qedit';
    qeditEl.style.display = 'none';
    dshwBodyAppend(qeditEl);
    if (!runtimeFlags.__dshwQeditBound) {
      runtimeFlags.__dshwQeditBound = true;
      lifetime.listen(document, 
        'pointerdown',
        function (e) {
          if (!qeditEl || qeditEl.style.display === 'none') return;
          if (
            e.target &&
            e.target.closest &&
            (e.target.closest('.dshwv-qedit') ||
              e.target.closest('.dshwv-rgbmenu') ||
              e.target.closest('.dshwv-custmenu') ||
              e.target.closest('.dshwv-rgbhead') ||
              e.target.closest('.dshwv-custbtn') ||
              e.target.closest('.dshwv-fontwrap') ||
              e.target.closest('.dshwv-usagepanel') ||
              e.target.closest('.dshwv-usage-mask') ||
              e.target.closest('.dshwv-resmask'))
          )
            return;
          try {
            if (qeditAnchorIs(e.target)) return;
          } catch (err) {}
          qeditClose();
        },
        true
      );
      lifetime.listen(document, 'keydown', function (e) {
        if (dshwvComposingNow()) return;
        if (e.key === 'Escape') qeditClose();
      });
    }
    return qeditEl;
  }
  function qeditClose() {
    if (qeditEl) qeditEl.style.display = 'none';
    qeditCtx = null;
  }
  function qeditAnchorIs(anchor) {
    try {
      if (!anchor) return false;
      if (!qeditEl || qeditEl.style.display === 'none') return false;
      var cur = qeditCtx && qeditCtx.anchor;
      return !!cur && (cur === anchor || (cur.contains && cur.contains(anchor)));
    } catch (err) {
      return false;
    }
  }
  function qeditToggleClose(anchor) {
    if (!qeditAnchorIs(anchor)) return false;
    qeditClose();
    return true;
  }
  function qRow() {
    var d = document.createElement('div');
    d.className = 'dshwv-qedit-row';
    return d;
  }
  function qLabel(t) {
    var s = document.createElement('label');
    s.textContent = t;
    return s;
  }
  function qeditPlace(anchorRect, widthPx, preferAbove) {
    try {
      var vp = viewport();
      var box = qeditEl;
      var w = Math.max(180, Math.min(widthPx || 320, vp.w - 16));
      box.style.width = w + 'px';
      box.style.display = 'block';
      var h = box.offsetHeight || 200;
      var left = anchorRect.left + anchorRect.width / 2 - w / 2;
      left = Math.max(8, Math.min(left, vp.w - w - 8));
      var top = preferAbove ? anchorRect.top - h - 8 : anchorRect.bottom + 6;
      if (preferAbove && top < 8) top = Math.min(8, anchorRect.bottom + 6);
      if (top + h > vp.h - 8) top = Math.max(8, vp.h - h - 8);
      if (top < 8) top = 8;
      box.style.left = Math.round(left) + 'px';
      box.style.top = Math.round(top) + 'px';
    } catch (err) {}
  }
  function qColorSelectBuild(current, onPick, opts) {
    opts = opts || {};
    var allowNone = !!opts.allowNone;
    var oLabel = opts.label || '颜色';
    var oHex = opts.defaultHex || '#503735';
    var oText = opts.defaultText || '默认';
    var row = qRow();
    row.appendChild(qLabel(oLabel));
    var wrap = document.createElement('div');
    wrap.className = 'dshwv-rgbwrap dshwv-qcolwrap';
    var head = document.createElement('button');
    head.type = 'button';
    head.className = 'dshwv-rgbhead';
    head.title = '颜色:纯色或跑马灯';
    wrap.appendChild(head);
    var menu = document.createElement('div');
    menu.className = 'dshwv-rgbmenu dshwv-qcolmenu';
    wrap.appendChild(menu);
    var sw = document.createElement('span');
    sw.className = 'dshwv-qcolorhost';
    function modeOf(v) {
      if (v === 'none') return allowNone ? 'none' : 'solid';
      if (v === 'solid' || isScheme(v)) return v;
      return allowNone ? 'none' : 'solid';
    }
    var curMode = modeOf(current);
    function isScheme(v) {
      for (var i = 0; i < QC_SCHEMES.length; i++) if (QC_SCHEMES[i][0] === v) return true;
      return false;
    }
    function labelOf(v) {
      if (v === 'none') return '无';
      if (v === 'solid') return '纯色';
      for (var i = 0; i < QC_SCHEMES.length; i++) if (QC_SCHEMES[i][0] === v) return QC_SCHEMES[i][1];
      return allowNone ? '无' : '纯色';
    }
    function renderSolid(hex, onSet) {
      sw.innerHTML = '';
      var ci = document.createElement('input');
      ci.type = 'color';
      ci.value = hex;
      ci.title = '选择纯色';
      ci.addEventListener('input', function () {
        if (onSet) onSet(ci.value);
      });
      ci.addEventListener('change', function () {
        if (onSet) onSet(ci.value);
      });
      sw.appendChild(ci);
      var def = document.createElement('button');
      def.type = 'button';
      def.className = 'dshwv-bubmini';
      def.textContent = oText;
      def.title = '恢复为' + oText + '色值';
      def.style.width = 'auto';
      def.style.padding = '0 6px';
      def.addEventListener('click', function () {
        if (onSet) onSet(oHex);
      });
      sw.appendChild(def);
    }
    function fill() {
      menu.innerHTML = '';
      function add(v, lab) {
        var o = document.createElement('div');
        o.className = 'dshwv-rgbopt' + (v === curMode ? ' dshwv-rgbcur' : '');
        if (v !== 'solid' && v !== 'none') {
          o.classList.add('optgrad');
          o.classList.add('opt-' + v);
        }
        o.textContent = (v === curMode ? '✓ ' : '') + lab;
        o.addEventListener('click', function () {
          curMode = v;
          closeMenu();
          if (onPick) onPick(v);
        });
        menu.appendChild(o);
      }
      if (allowNone) add('none', '无');
      add('solid', '纯色');
      for (var i = 0; i < QC_SCHEMES.length; i++) add(QC_SCHEMES[i][0], QC_SCHEMES[i][1]);
    }
    var hexSetter = null;
    function sync(mode, hex, onSet) {
      curMode = modeOf(mode);
      hexSetter = onSet || null;
      head.textContent = labelOf(curMode);
      if (curMode === 'solid')
        renderSolid(hex || oHex, function (h) {
          if (hexSetter) hexSetter(h);
        });
      else sw.innerHTML = '';
      fill();
    }
    function closeMenu() {
      menu.classList.remove('dshwv-rgbopen');
      bubbleColorOpenMenu = null;
    }
    head.addEventListener('click', function (e) {
      e.stopPropagation();
      if (bubbleColorOpenMenu === menu) {
        closeMenu();
        return;
      }
      if (bubbleColorOpenMenu) bubbleColorOpenMenu.classList.remove('dshwv-rgbopen');
      fill();
      bubbleColorOpenMenu = menu;
      dshwDropOpen(menu, head);
    });
    if (!runtimeFlags.__dshwColorBound) {
      runtimeFlags.__dshwColorBound = true;
      lifetime.listen(document, 
        'pointerdown',
        function (e) {
          if (!bubbleColorOpenMenu) return;
          try {
            if (
              e.target &&
              e.target.closest &&
              (e.target.closest('.dshwv-qcolwrap') || e.target.closest('.dshwv-rgbmenu'))
            )
              return;
          } catch (err) {}
          bubbleColorOpenMenu.classList.remove('dshwv-rgbopen');
          bubbleColorOpenMenu = null;
        },
        true
      );
    }
    row.appendChild(wrap);
    row.appendChild(sw);
    fill();
    return {
      row: row,
      sync: sync
    };
  }
  function qStyleChecksBuild(getBool, setBool) {
    var row = qRow();
    [
      ['加粗', 'bold'],
      ['斜体', 'italic'],
      ['下划线', 'ul']
    ].forEach(function (item) {
      var lab = document.createElement('label');
      lab.style.display = 'inline-flex';
      lab.style.alignItems = 'center';
      lab.style.gap = '3px';
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.setAttribute('role', 'switch');
      cb.checked = !!getBool(item[1]);
      cb.addEventListener('change', function () {
        setBool(item[1], cb.checked);
      });
      lab.appendChild(cb);
      lab.appendChild(document.createTextNode(item[0]));
      row.appendChild(lab);
    });
    return row;
  }
  function openQuickTextEditor(m, anchorBtn) {
    if (!m || (m.type !== 'text' && m.type !== 'link')) return;
    if (qeditToggleClose(anchorBtn)) return;
    qeditClose();
    var box = qeditEnsure();
    box.innerHTML = '';
    qeditCtx = {
      kind: m.type === 'link' ? 'link' : 'text',
      m: m,
      anchor: anchorBtn || null
    };
    function changed() {
      try {
        renderBubblePv();
      } catch (err) {}
    }
    var r0 = qRow();
    r0.appendChild(qLabel(m.type === 'link' ? '链接文字' : '内容'));
    var tx = document.createElement('input');
    tx.type = 'text';
    tx.maxLength = 60;
    tx.className = 'dshwv-qedit-content';
    tx.value = m.text || '';
    tx.addEventListener('input', function () {
      m.text = tx.value || ' ';
      changed();
    });
    r0.appendChild(tx);
    box.appendChild(r0);
    if (m.type === 'link') {
      var rUrl = qRow();
      rUrl.appendChild(qLabel('链接'));
      var uInp = document.createElement('input');
      uInp.type = 'text';
      uInp.className = 'dshwv-qedit-content';
      uInp.value = m.url || '';
      uInp.placeholder = 'https:// …';
      uInp.title = '点击打开;需以 http:// 或 https:// 开头';
      uInp.addEventListener('input', function () {
        m.url = uInp.value || '';
      });
      rUrl.appendChild(uInp);
      box.appendChild(rUrl);
    }
    box.appendChild(
      bubbleFontEditRow(
        function () {
          return m.fontFamily || '';
        },
        function (v) {
          m.fontFamily = v || '';
          changed();
        }
      )
    );
    var r1 = qRow();
    r1.appendChild(qLabel('字号'));
    var sz = document.createElement('input');
    sz.type = 'range';
    sz.min = '1';
    sz.max = '50';
    sz.step = '1';
    sz.className = 'dshwv-range';
    sz.style.flex = '1';
    sz.value = String(Math.max(1, Math.min(50, Math.round(Number(m.size) || 6))));
    var szNum = document.createElement('span');
    szNum.className = 'dshwv-volpct';
    szNum.textContent = sz.value;
    sz.addEventListener('input', function () {
      m.size = Math.round(Number(sz.value) || 3);
      szNum.textContent = sz.value;
      changed();
    });
    r1.appendChild(sz);
    r1.appendChild(szNum);
    box.appendChild(r1);
    box.appendChild(
      qStyleChecksBuild(
        function (k) {
          return m[k] === true;
        },
        function (k, v) {
          m[k] = v;
          changed();
        }
      )
    );
    var grpT = document.createElement('div');
    grpT.className = 'dshwv-peakrow';
    var curColor = m.rgb ? m.rgb : 'solid';
    var cc = qColorSelectBuild(curColor, function (v) {
      onPick(v);
    });
    grpT.appendChild(cc.row);
    function onPick(v) {
      if (v === 'solid') {
        m.rgb = '';
        if (!m.color) m.color = '#503735';
      } else {
        m.rgb = v;
        m.color = '';
      }
      cc.sync(v === 'solid' ? 'solid' : v, m.color, function (hex) {
        m.color = hex;
        changed();
      });
      changed();
    }
    var bgCurT = m.bgRgb ? m.bgRgb : m.bg ? 'solid' : 'none';
    var bgt = qColorSelectBuild(
      bgCurT,
      function (v) {
        if (v === 'none') {
          m.bgRgb = '';
          m.bg = '';
        } else if (v === 'solid') {
          m.bgRgb = '';
          if (!m.bg) m.bg = '#f5e7d9';
        } else {
          m.bgRgb = v;
          m.bg = '';
        }
        bgt.sync(v === 'none' ? 'none' : v, m.bg, function (hex) {
          m.bg = hex;
          changed();
        });
        changed();
      },
      {
        label: '底色',
        defaultHex: '#f5e7d9',
        defaultText: '默认',
        allowNone: true
      }
    );
    grpT.appendChild(bgt.row);
    box.appendChild(grpT);
    cc.sync(curColor, m.color || '#503735', function (hex) {
      m.color = hex;
      changed();
    });
    bgt.sync(bgCurT, m.bg || '#f5e7d9', function (hex) {
      m.bg = hex;
      changed();
    });
    try {
      var pr = bubblePvPrevEl.getBoundingClientRect();
      qeditPlace(pr, Math.max(230, Math.round(pr.width - 24)), true);
    } catch (err) {
      qeditPlace(
        {
          left: 40,
          right: 360,
          top: 200,
          bottom: 300,
          width: 320
        },
        320,
        false
      );
    }
  }
  function openQuickModuleEditor(m) {
    openModuleEditor(
      m,
      function (value) {
        Object.assign(m, value);
        renderBubblePv();
      },
      false
    );
  }
  function openQuickSentenceEditor(line, mod, rowTx, anchorBtn) {
    if (!line) return;
    if (qeditToggleClose(anchorBtn)) return;
    qeditClose();
    var box = qeditEnsure();
    box.innerHTML = '';
    qeditCtx = {
      kind: 'line',
      line: line,
      mod: mod,
      anchor: anchorBtn || null
    };
    function lv(lk, mk, dft) {
      var v = line[lk];
      if (v !== void 0 && v !== null) return v;
      var mv = mod[lk];
      if (mv !== void 0 && mv !== null) return mv;
      return dft;
    }
    var r0 = qRow();
    r0.appendChild(qLabel('句子'));
    var tx = document.createElement('input');
    tx.type = 'text';
    tx.className = 'dshwv-qedit-content';
    tx.value = line.t || '';
    tx.addEventListener('input', function () {
      line.t = tx.value || ' ';
      try {
        if (rowTx) rowTx.value = tx.value || '';
      } catch (err) {}
    });
    r0.appendChild(tx);
    box.appendChild(r0);
    box.appendChild(
      bubbleFontEditRow(
        function () {
          return lv('fontFamily', 'fontFamily', '') || '';
        },
        function (v) {
          line.fontFamily = v || '';
        }
      )
    );
    var r1 = qRow();
    r1.appendChild(qLabel('字号'));
    var sz = document.createElement('input');
    sz.type = 'range';
    sz.min = '1';
    sz.max = '50';
    sz.step = '1';
    sz.className = 'dshwv-range';
    sz.style.flex = '1';
    sz.value = String(Math.max(1, Math.min(50, Math.round(Number(lv('size', 'size', 6))))));
    var szNum = document.createElement('span');
    szNum.className = 'dshwv-volpct';
    szNum.textContent = sz.value;
    sz.addEventListener('input', function () {
      line.size = Math.round(Number(sz.value) || 3);
      szNum.textContent = sz.value;
    });
    r1.appendChild(sz);
    r1.appendChild(szNum);
    box.appendChild(r1);
    box.appendChild(
      qStyleChecksBuild(
        function (k) {
          return !!lv(k, k, false);
        },
        function (k, v) {
          line[k] = v;
        }
      )
    );
    var curColor = lv('rgb', 'rgb', '') || 'solid';
    var cc = qColorSelectBuild(curColor, function (v) {
      onPick(v);
    });
    box.appendChild(cc.row);
    function onPick(v) {
      if (v === 'solid') {
        line.rgb = '';
        if (!line.color) line.color = '#503735';
      } else {
        line.rgb = v;
        line.color = '';
      }
      cc.sync(v === 'solid' ? 'solid' : v, line.color, function (hex) {
        line.color = hex;
      });
    }
    cc.sync(curColor, line.color || mod.color || '#503735', function (hex) {
      line.color = hex;
    });
    var lineBgV = line.bgRgb ? line.bgRgb : line.bg ? 'solid' : mod.bgRgb ? mod.bgRgb : mod.bg ? 'solid' : 'none';
    var lineBgHex0 = line.bg || mod.bg || '#f5e7d9';
    var bgcc2 = qColorSelectBuild(
      lineBgV,
      function (v) {
        if (v === 'none') {
          line.bgRgb = '';
          line.bg = '';
        } else if (v === 'solid') {
          line.bgRgb = '';
          if (!line.bg) line.bg = lineBgHex0;
        } else {
          line.bgRgb = v;
          line.bg = '';
        }
        bgcc2.sync(v === 'none' ? 'none' : v, line.bg || lineBgHex0, function (h) {
          line.bg = h;
        });
      },
      {
        label: '底色',
        defaultHex: lineBgHex0,
        defaultText: '默认',
        allowNone: true
      }
    );
    box.appendChild(bgcc2.row);
    bgcc2.sync(lineBgV, lineBgHex0, function (h) {
      line.bg = h;
    });
    var r = anchorBtn
      ? anchorBtn.getBoundingClientRect()
      : {
          left: 40,
          right: 360,
          top: 200,
          bottom: 260,
          width: 320
        };
    qeditPlace(r, 340, false);
  }
  function renderBubblePal() {
    bubblePalEl.innerHTML = '';
    var defs = [
      {
        key: 'text',
        label: '文本',
        cb: function () {
          bubbleModuleAdd({
            type: 'text',
            text: '新内容',
            size: 6,
            bold: true
          });
        }
      },
      {
        key: 'random',
        label: '随机语句',
        cb: function () {
          bubbleModuleAdd(bubbleCloneModule(bubbleDefaultSecondModules()[0]));
        }
      },
      {
        key: 'link',
        label: '超链接',
        cb: function () {
          bubbleModuleAdd(bubblePaletteModule('link'));
        }
      },
      {
        key: 'image',
        label: '图片/动图',
        cb: function () {
          bubblePickImageToAdd();
        }
      },
      {
        key: 'randimg',
        label: '随机图片',
        cb: function () {
          bubbleModuleNew({
            type: 'randimg',
            imgs: [],
            imgScale: 1
          });
        }
      }
    ];
    for (var i = 0; i < defs.length; i++)
      (function (d) {
        var chip = document.createElement('div');
        chip.className = 'dshwv-palchip';
        chip.tabIndex = 0;
        chip.setAttribute('role', 'button');
        chip.setAttribute('data-pal', d.key);
        chip.textContent = d.label;
        chip.title = d.pin ? '内置数值模块(内容锁定)' : '点击加入泡泡';
        chip.draggable = true;
        chip.addEventListener('click', function (e) {
          e.stopPropagation();
          d.cb();
        });
        chip.addEventListener('dragstart', function (e) {
          try {
            e.dataTransfer.setData('text/plain', d.key);
          } catch (err) {}
          bubbleDragKey = d.key;
        });
        bubblePalEl.appendChild(chip);
      })(defs[i]);
    for (var li = 0; li < bubbleLib.length; li++)
      (function (lb) {
        var chip = document.createElement('div');
        chip.className = 'dshwv-libchip';
        chip.title = '从模块库加入: ' + lb.name;
        var body = document.createElement('div');
        body.className = 'dshwv-palchip';
        body.tabIndex = 0;
        body.setAttribute('role', 'button');
        body.setAttribute('data-pal', 'lib:' + lb.id);
        body.textContent = '▦ ' + lb.name;
        body.draggable = true;
        body.addEventListener('click', function (e) {
          e.stopPropagation();
          bubbleModuleAdd(bubbleCloneModule(lb.module));
        });
        body.addEventListener('dragstart', function (e) {
          try {
            e.dataTransfer.setData('text/plain', 'lib:' + lb.id);
          } catch (err) {}
          bubbleDragKey = 'lib:' + lb.id;
        });
        chip.appendChild(body);
        var del = document.createElement('button');
        del.type = 'button';
        del.className = 'dshwv-libdel';
        del.textContent = '✕';
        del.title = '从模块库删除: ' + lb.name;
        del.addEventListener('click', function (e) {
          e.stopPropagation();
          showConfirm('从模块库删除「' + lb.name + '」?', function () {
            bubbleLibDel(lb.id);
            if (bubblePalEl) renderBubblePal();
          });
        });
        chip.appendChild(del);
        bubblePalEl.appendChild(chip);
      })(bubbleLib[li]);
    var newChip = document.createElement('div');
    newChip.className = 'dshwv-paladd';
    newChip.tabIndex = 0;
    newChip.setAttribute('role', 'button');
    newChip.textContent = '+ 新建模块';
    newChip.title = '新建模块(先选类型:文本/随机语句/图片动图/随机图片)';
    newChip.draggable = true;
    newChip.addEventListener('click', function (e) {
      e.stopPropagation();
      bubbleModuleWizard();
    });
    newChip.addEventListener('dragstart', function (e) {
      try {
        e.dataTransfer.setData('text/plain', 'wizard');
      } catch (err) {}
      bubbleDragKey = 'wizard';
    });
    bubblePalEl.appendChild(newChip);
  }
  function bubbleModuleWizard() {
    bubbleModuleNew(
      {
        type: 'text',
        text: '新内容',
        size: 6
      },
      true
    );
  }
  function bubbleLibById(id) {
    for (var i = 0; i < bubbleLib.length; i++) if (bubbleLib[i].id === id) return bubbleLib[i];
    return null;
  }
  var bubbleDragKey = null;
  function bubbleItemHasImage() {
    try {
      var it = bubbleEditTarget();
      if (!it || !it.modules) return false;
      for (var i = 0; i < it.modules.length; i++) if (bubbleIsImgMod(it.modules[i])) return true;
    } catch (err) {}
    return false;
  }
  function bubbleWarnOneImage() {
    showConfirm(
      '一个泡泡只能有一个图片类模块(图片/动图 或 随机图片)。当前泡泡已含图片,请先修改或删除现有图片模块后再添加。',
      function () {},
      '知道了'
    );
  }
  function bubbleModuleAdd(m) {
    try {
      var it = bubbleEditTarget();
      if (!it) return;
      if (!it.modules) it.modules = [];
      if (m && bubbleIsImgMod(m) && bubbleItemHasImage()) {
        bubbleWarnOneImage();
        return;
      }
      if (bubbleRowsOf(it.modules).length >= BUBBLE_PV_ROW_MAX) {
        bubblePvWarn('泡泡最多 ' + BUBBLE_PV_ROW_MAX + ' 行,无法再加新行');
        return;
      }
      it.modules.push(m);
      renderBubblePv();
    } catch (err) {}
  }
  function bubbleModuleNew(m, isNew) {
    openModuleEditor(
      m,
      function (saved) {
        if (saved) bubbleModuleAdd(saved);
      },
      isNew
    );
  }
  function bubblePickImageToAdd() {
    if (bubbleItemHasImage()) {
      bubbleWarnOneImage();
      return;
    }
    bubbleModuleNew({
      type: 'image',
      imgId: '',
      size: 6
    });
  }
  var BUBBLE_PV_ROW_MAX = 6;
  var BUBBLE_PV_MOD_MAX = 6;
  var bubbleModDrag = null;
  var bubblePvZone = '';
  function bubblePvWarn(msg) {
    showConfirm(msg, function () {}, '知道了');
  }
  function bubblePvRowModel() {
    var it = bubbleEditTarget();
    if (!it || !Array.isArray(it.modules)) return [];
    return bubbleRowsOf(it.modules);
  }
  function bubblePvRowCommit(rows) {
    var it = bubbleEditTarget();
    if (!it) return;
    it.modules = bubbleRowsFlat(rows);
    renderBubblePv();
  }
  function bubbleModuleEdit(m, anchorBtn) {
    try {
      if (m && (m.type === 'text' || m.type === 'link')) {
        openQuickTextEditor(m, anchorBtn);
        return;
      }
      if (m && false) {
        openQuickModuleEditor(m, anchorBtn);
        return;
      }
      openModuleEditor(m, function (saved) {
        if (saved) renderBubblePv();
      });
    } catch (err) {}
  }
  function bubblePvDelBlock(ri, mi) {
    var rows = bubblePvRowModel();
    if (!rows[ri] || mi >= rows[ri].length) return;
    rows[ri].splice(mi, 1);
    if (!rows[ri].length) rows.splice(ri, 1);
    bubblePvRowCommit(rows);
  }
  function bubblePvMoveRow(fromRow, toRow, zone) {
    var rows = bubblePvRowModel();
    if (fromRow < 0 || fromRow >= rows.length || toRow < 0 || toRow >= rows.length || fromRow === toRow) return;
    var target = rows[toRow];
    var moved = rows.splice(fromRow, 1)[0];
    var t = rows.indexOf(target);
    if (t < 0) {
      rows.push(moved);
      bubblePvRowCommit(rows);
      return;
    }
    rows.splice(zone === 'after' ? t + 1 : t, 0, moved);
    bubblePvRowCommit(rows);
  }
  function bubblePvDropBlock(riFrom, miFrom, riTarget, zone) {
    try {
      var rows = bubblePvRowModel();
      if (!rows[riFrom] || miFrom >= rows[riFrom].length || !rows[riTarget]) return;
      var m = rows[riFrom][miFrom];
      if (!m || typeof m !== 'object') return;
      var tRow = rows[riTarget];
      var imageInvolved = bubbleIsImgMod(m) || bubbleIsImgMod(tRow[0]);
      if (imageInvolved && (zone === 'pairL' || zone === 'pairR')) zone = 'before';
      rows[riFrom].splice(miFrom, 1);
      if (!rows[riFrom].length) rows.splice(riFrom, 1);
      var tIdx = -1;
      for (var i = 0; i < rows.length; i++)
        if (rows[i] === tRow) {
          tIdx = i;
          break;
        }
      if (tIdx >= 0 && (zone === 'pairL' || zone === 'pairR')) {
        var tgt = rows[tIdx];
        if (!bubbleIsImgMod(m) && !bubbleIsImgMod(tgt[0])) {
          if (tgt.length >= BUBBLE_PV_MOD_MAX) {
            bubblePvWarn('同一行最多 ' + BUBBLE_PV_MOD_MAX + ' 个模块,无法再并入');
            return;
          }
          tgt.splice(zone === 'pairL' ? 0 : tgt.length, 0, m);
          bubblePvRowCommit(rows);
          return;
        }
        zone = 'before';
      }
      if (rows.length >= BUBBLE_PV_ROW_MAX) {
        bubblePvWarn('泡泡最多 ' + BUBBLE_PV_ROW_MAX + ' 行,无法另起新行');
        return;
      }
      var at = tIdx >= 0 ? (zone === 'after' ? tIdx + 1 : tIdx) : Math.min(riFrom, rows.length);
      rows.splice(at, 0, [m]);
      bubblePvRowCommit(rows);
    } catch (err) {}
  }
  function bubblePvDropBlockEnd(riFrom, miFrom) {
    var rows = bubblePvRowModel();
    if (!rows[riFrom] || miFrom >= rows[riFrom].length) return;
    var m = rows[riFrom][miFrom];
    rows[riFrom].splice(miFrom, 1);
    if (!rows[riFrom].length) rows.splice(riFrom, 1);
    if (rows.length >= BUBBLE_PV_ROW_MAX) {
      bubblePvWarn('泡泡最多 ' + BUBBLE_PV_ROW_MAX + ' 行,无法再另起一行');
      return;
    }
    rows.push([m]);
    bubblePvRowCommit(rows);
  }
  function bubblePvMoveRowEnd(fromRow) {
    var rows = bubblePvRowModel();
    if (fromRow < 0 || fromRow >= rows.length) return;
    rows.push(rows.splice(fromRow, 1)[0]);
    bubblePvRowCommit(rows);
  }
  function bubblePvAddToRow(ri) {
    var rows = bubblePvRowModel();
    if (!rows[ri]) return;
    if (rows[ri].length >= BUBBLE_PV_MOD_MAX) {
      bubblePvWarn('同一行最多 ' + BUBBLE_PV_MOD_MAX + ' 个模块');
      return;
    }
    rows[ri].push({
      type: 'text',
      text: '新内容',
      size: 6,
      bold: true
    });
    bubblePvRowCommit(rows);
  }
  function bubblePvPaletteToRow(key, ri) {
    try {
      var rows = bubblePvRowModel();
      if (!rows[ri]) return;
      var tgt = rows[ri];
      if (bubbleIsImgMod(tgt[0])) {
        bubblePvWarn('该行是图片类模块(图片/随机图片,独占一行):请拖到下方空白区另起一行');
        return;
      }
      if (key === 'image' || key === 'randimg') {
        bubblePvWarn('图片模块必须独占一整行:请拖到下方空白区新增');
        return;
      }
      if (key === 'wizard') key = 'text';
      var m = bubblePaletteModule(key);
      if (!m) return;
      if (tgt.length >= BUBBLE_PV_MOD_MAX) {
        bubblePvWarn('同一行最多 ' + BUBBLE_PV_MOD_MAX + ' 个模块,无法再加入');
        return;
      }
      tgt.push(m);
      bubblePvRowCommit(rows);
    } catch (err) {}
  }
  function bubblePaletteModule(key) {
    if (key === 'text')
      return {
        type: 'text',
        text: '新内容',
        size: 6,
        bold: true
      };
    if (key === 'link')
      return {
        type: 'link',
        text: '打开链接',
        url: '',
        size: 6,
        color: '#843640'
      };
    if (key === 'randimg')
      return {
        type: 'randimg',
        imgs: [],
        imgScale: 1
      };
    if (key === 'random') return bubbleCloneModule(bubbleDefaultSecondModules()[0]);
    if (typeof key === 'string' && key.indexOf('lib:') === 0) {
      var lb = bubbleLibById(key.slice(4));
      return lb ? bubbleCloneModule(lb.module) : null;
    }
    return null;
  }
  var PV_TOUCH_HOLD_MS = 400;
  var PV_TOUCH_SLOP = 8;
  var PV_TOUCH_BAND = 0.2;
  var pvTouchArm = null;
  var pvTouchDrag = null;
  var pvTouchSuppressAt = 0;
  function pvTouchBars() {
    try {
      return bubblePvEl ? [].slice.call(bubblePvEl.querySelectorAll('.dshwv-pvrow')) : [];
    } catch (err) {
      return [];
    }
  }
  function pvTouchBarIndexOf(bar) {
    var bars = pvTouchBars();
    for (var i = 0; i < bars.length; i++) if (bars[i] === bar) return i;
    return -1;
  }
  function pvTouchClearHighlight() {
    var bars = pvTouchBars();
    for (var i = 0; i < bars.length; i++) {
      bars[i].style.boxShadow = '';
      bars[i].style.outline = '';
    }
  }
  function pvTouchArmCancel() {
    if (pvTouchArm && pvTouchArm.timer) clearTimeout(pvTouchArm.timer);
    pvTouchArm = null;
  }
  function pvTouchDetach() {
    try {
      document.removeEventListener('touchmove', pvTouchMove, true);
      document.removeEventListener('touchend', pvTouchEnd, true);
      document.removeEventListener('touchcancel', pvTouchEnd, true);
    } catch (err) {}
  }
  function pvTouchEnter() {
    var a = pvTouchArm;
    if (!a) return;
    pvTouchArm = null;
    pvTouchDrag = {
      kind: a.kind,
      el: a.el,
      ri: a.ri,
      mi: a.mi,
      key: a.key,
      y0: a.y,
      dy: 0,
      ri2: -1,
      zone: ''
    };
    pvTouchSuppressAt = Date.now() + 700;
    try {
      a.el.classList.add('dshwv-pv-dragging');
      if (navigator && navigator.vibrate) navigator.vibrate(10);
    } catch (err) {}
  }
  function pvTouchStart(e) {
    try {
      if (pvTouchDrag || pvTouchArm) return;
      if (!e.touches || e.touches.length !== 1) return;
      var t = e.touches[0];
      var el = e.target;
      if (!el || !el.closest) return;
      if (el.closest('button')) return;
      var bar = el.closest('.dshwv-pvrow');
      var grip = el.closest('.dshwv-pvdrag');
      var blk = el.closest('.dshwv-pvmod');
      var pal = el.closest('[data-pal]');
      var kind = '',
        ri = -1,
        mi = -1,
        key = '';
      if (pal) {
        kind = 'pal';
        key = pal.getAttribute('data-pal') || '';
        el = pal;
      } else if (grip && bar) {
        kind = 'row';
        ri = pvTouchBarIndexOf(bar);
        el = grip;
      } else if (blk && bar) {
        kind = 'mod';
        ri = pvTouchBarIndexOf(bar);
        mi = [].slice.call(bar.querySelectorAll('.dshwv-pvmod')).indexOf(blk);
        el = blk;
      } else return;
      if (kind === 'pal') {
        if (!key) return;
      } else if (ri < 0 || (kind === 'mod' && mi < 0)) return;
      try {
        el.draggable = false;
      } catch (err) {}
      pvTouchArm = {
        kind: kind,
        el: el,
        ri: ri,
        mi: mi,
        key: key,
        x: t.clientX,
        y: t.clientY,
        timer: setTimeout(pvTouchEnter, PV_TOUCH_HOLD_MS)
      };
      lifetime.listen(document, 'touchmove', pvTouchMove, {
        capture: true,
        passive: false
      });
      lifetime.listen(document, 'touchend', pvTouchEnd, true);
      lifetime.listen(document, 'touchcancel', pvTouchEnd, true);
    } catch (err) {}
  }
  function pvTouchMove(e) {
    try {
      var t = e.touches && e.touches[0];
      if (!t) return;
      if (pvTouchArm) {
        var dx = t.clientX - pvTouchArm.x;
        var dy = t.clientY - pvTouchArm.y;
        if (dx * dx + dy * dy > PV_TOUCH_SLOP * PV_TOUCH_SLOP) pvTouchArmCancel();
        return;
      }
      if (!pvTouchDrag) return;
      if (e.touches.length > 1) {
        pvTouchFinish(false);
        return;
      }
      try {
        e.preventDefault();
      } catch (err) {}
      pvTouchDrag.dy = t.clientY - pvTouchDrag.y0;
      try {
        pvTouchDrag.el.style.transform = 'translateY(' + pvTouchDrag.dy + 'px)';
      } catch (err) {}
      var bars = pvTouchBars();
      var ri2 = -1;
      var zone = '';
      for (var i = 0; i < bars.length; i++) {
        var rc = bars[i].getBoundingClientRect();
        if (!rc.width) continue;
        if (t.clientY < rc.top || t.clientY > rc.bottom) continue;
        ri2 = i;
        if (pvTouchDrag.kind === 'pal') {
          zone = 'join';
          break;
        }
        var xRel = (t.clientX - rc.left) / rc.width;
        if (pvTouchDrag.kind === 'mod' && xRel < PV_TOUCH_BAND) {
          zone = 'pairL';
          break;
        }
        if (pvTouchDrag.kind === 'mod' && xRel > 1 - PV_TOUCH_BAND) {
          zone = 'pairR';
          break;
        }
        zone = t.clientY < rc.top + rc.height / 2 ? 'before' : 'after';
        break;
      }
      pvTouchDrag.ri2 = ri2;
      pvTouchDrag.zone = zone;
      pvTouchClearHighlight();
      if (ri2 >= 0 && bars[ri2])
        if (zone === 'join') bars[ri2].style.outline = '2px solid rgba(108,73,63,.55)';
        else {
          var sh = bubbleDropShadow(zone);
          if (sh) bars[ri2].style.boxShadow = sh;
        }
    } catch (err) {}
  }
  function pvTouchFinish(apply) {
    var d = pvTouchDrag;
    pvTouchDrag = null;
    pvTouchArmCancel();
    pvTouchDetach();
    if (!d) return;
    pvTouchSuppressAt = Date.now() + 700;
    try {
      d.el.classList.remove('dshwv-pv-dragging');
      d.el.style.transform = '';
      pvTouchClearHighlight();
    } catch (err) {}
    if (!apply) return;
    try {
      if (d.kind === 'row') {
        if (d.ri2 < 0) {
          bubblePvMoveRowEnd(d.ri);
          return;
        }
        if (d.ri2 !== d.ri) bubblePvMoveRow(d.ri, d.ri2, d.zone === 'after' ? 'after' : 'before');
        return;
      }
      if (d.kind === 'mod') {
        if (d.ri2 < 0) {
          bubblePvDropBlockEnd(d.ri, d.mi);
          return;
        }
        var z = d.zone === 'pairL' || d.zone === 'pairR' || d.zone === 'after' ? d.zone : 'before';
        bubblePvDropBlock(d.ri, d.mi, d.ri2, z);
        return;
      }
      if (d.kind === 'pal') {
        if (d.ri2 < 0) {
          if (d.key === 'image') {
            bubblePickImageToAdd();
            return;
          }
          var m = bubblePaletteModule(d.key);
          if (m) bubbleModuleAdd(m);
          return;
        }
        bubblePvPaletteToRow(d.key, d.ri2);
        return;
      }
    } catch (err) {}
  }
  function pvTouchEnd(e) {
    try {
      if (e && e.touches && e.touches.length > 0) return;
    } catch (err) {}
    pvTouchFinish(true);
  }
  lifetime.listen(document, 'touchstart', pvTouchStart, {
    passive: true
  });
  lifetime.listen(document, 
    'click',
    function (e) {
      try {
        if (Date.now() >= pvTouchSuppressAt) return;
        if (!e.target || !e.target.closest) return;
        if (
          !e.target.closest('.dshwv-bubpvbox') &&
          !e.target.closest('.dshwv-bubpal') &&
          !e.target.closest('[data-pal]')
        )
          return;
        e.preventDefault();
        e.stopPropagation();
      } catch (err) {}
    },
    true
  );
  function renderBubblePv() {
    bubblePvEl.innerHTML = '';
    var it = bubbleEditTarget();
    if (!it) return;
    var rows = bubbleRowsOf(it.modules || []);
    for (var r = 0; r < rows.length; r++)
      (function (ri, rowMods) {
        var isImgRow = bubbleIsImgMod(rowMods[0]);
        var bar = document.createElement('div');
        bar.className = 'dshwv-pvrow dshwv-pvrowline';
        bar.title = isImgRow
          ? bubbleModuleSummary(rowMods[0]) + ' 独占一行:拖 ⠿ 可整行排序'
          : '同一行模块并排(≤6):拖 ⠿ 整行排序;拖模块块到某行左/右边缘=并入该行,上/下=另起一行';
        var grip = document.createElement('span');
        grip.className = 'dshwv-pvdrag';
        grip.textContent = '⠿';
        grip.title = '按住拖动整行排序';
        grip.draggable = true;
        grip.addEventListener('dragstart', function (e) {
          e.stopPropagation();
          try {
            e.dataTransfer.setData('text/plain', 'prow:' + ri);
          } catch (err) {}
          bubbleRowDragIdx = ri;
          bubbleModDrag = null;
          bubblePvZone = '';
        });
        grip.addEventListener('dragend', function () {
          bubbleRowDragIdx = null;
          bubblePvZone = '';
        });
        bar.appendChild(grip);
        for (var mi = 0; mi < rowMods.length; mi++)
          (function (m, mIdx) {
            var blk = document.createElement('div');
            blk.className = 'dshwv-pvmod' + (bubbleIsImgMod(m) ? ' dshwv-pvimg' : '');
            blk.draggable = true;
            blk.title = isImgRow
              ? bubbleModuleSummary(m) + '(独占一行,可整行排序)'
              : '拖动到某行:左/右边缘=并入该行首/尾,上/下=另起一行';
            blk.addEventListener('dragstart', function (e) {
              e.stopPropagation();
              try {
                e.dataTransfer.setData('text/plain', 'mod:' + ri + ':' + mIdx);
              } catch (err) {}
              bubbleRowDragIdx = null;
              bubbleModDrag = {
                ri: ri,
                mi: mIdx
              };
              bubblePvZone = '';
            });
            blk.addEventListener('dragend', function () {
              bubbleModDrag = null;
              bubblePvZone = '';
            });
            var lab = document.createElement('span');
            lab.className = 'dshwv-pvlab';
            lab.textContent = bubbleModuleListLabel(m);
            lab.title = '点击编辑该模块(内容/样式)';
            lab.addEventListener('click', function (e) {
              e.stopPropagation();
              bubbleModuleEdit(m, lab);
            });
            blk.appendChild(lab);
            var ed = document.createElement('button');
            ed.type = 'button';
            ed.className = 'dshwv-bubmini';
            ed.textContent = '✎';
            ed.title = '编辑该模块(内容/样式)';
            ed.addEventListener('click', function (e) {
              e.stopPropagation();
              bubbleModuleEdit(m, ed);
            });
            blk.appendChild(ed);
            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'dshwv-bubmini';
            del.textContent = '✕';
            del.title = '删除该模块';
            del.addEventListener('click', function (e) {
              e.stopPropagation();
              bubblePvDelBlock(ri, mIdx);
            });
            blk.appendChild(del);
            bar.appendChild(blk);
          })(rowMods[mi], mi);
        if (!isImgRow) {
          var add = document.createElement('button');
          add.type = 'button';
          add.className = 'dshwv-pvadd';
          add.textContent = '+';
          add.title = '把模块加入同一行(默认文本,并排显示;其余类型可把上方色板拖进本行)';
          add.addEventListener('click', function (e) {
            e.stopPropagation();
            bubblePvAddToRow(ri);
          });
          bar.appendChild(add);
        }
        function highlight(zone) {
          bubblePvZone = zone;
          bar.style.boxShadow = '';
          bar.style.outline = '';
          if (zone === 'join') bar.style.outline = '2px solid rgba(108,73,63,.55)';
          else {
            var sh = bubbleDropShadow(zone);
            if (sh) bar.style.boxShadow = sh;
          }
        }
        bar.addEventListener('dragover', function (e) {
          try {
            var isMod = !!bubbleModDrag;
            var isRow = bubbleRowDragIdx !== null && bubbleRowDragIdx !== void 0;
            var isPal = !isMod && !isRow && !!bubbleDragKey;
            if (!isMod && !isRow && !isPal) return;
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            var rc = bar.getBoundingClientRect();
            if (!rc.width) return;
            if (isPal) {
              highlight('join');
              return;
            }
            var x = e.clientX - rc.left;
            if (isMod && x < rc.width * 0.2) {
              highlight('pairL');
              return;
            }
            if (isMod && x > rc.width * 0.8) {
              highlight('pairR');
              return;
            }
            highlight(e.clientY - rc.top < rc.height / 2 ? 'before' : 'after');
          } catch (err) {}
        });
        bar.addEventListener('dragleave', function () {
          bubblePvZone = '';
          bar.style.boxShadow = '';
          bar.style.outline = '';
        });
        bar.addEventListener('drop', function (e) {
          try {
            e.preventDefault();
            e.stopPropagation();
            var zone = bubblePvZone;
            bubblePvZone = '';
            bar.style.boxShadow = '';
            bar.style.outline = '';
            if (bubbleRowDragIdx !== null && bubbleRowDragIdx !== void 0) {
              var fromRow = bubbleRowDragIdx;
              bubbleRowDragIdx = null;
              if (fromRow !== ri) bubblePvMoveRow(fromRow, ri, zone);
              return;
            }
            if (bubbleModDrag) {
              var md = bubbleModDrag;
              bubbleModDrag = null;
              if (zone === 'join') zone = 'after';
              bubblePvDropBlock(md.ri, md.mi, ri, zone);
              return;
            }
            if (bubbleDragKey) {
              var key = bubbleDragKey;
              bubbleDragKey = null;
              bubblePvPaletteToRow(key, ri);
              return;
            }
          } catch (err) {}
        });
        bubblePvEl.appendChild(bar);
      })(r, rows[r]);
    try {
      var rw = (root && (root.offsetWidth || root.getBoundingClientRect().width)) || 280;
      var fr = null;
      var ov = null;
      try {
        fr = resolveFrameForStep(it);
        ov = it && it.frameOverride && typeof it.frameOverride === 'object' ? it.frameOverride : null;
      } catch (err) {}
      bubblePreviewInto(bubblePvPrevEl, it.modules || [], Math.min(rw, 408), {
        frame: fr,
        override: ov
      });
    } catch (err) {}
  }
  var bubbleRowDragIdx = null;
  function bubbleItemDiscard() {
    try {
      var idx = bubbleEditItemIdx;
      var snap = bubbleItemSnap;
      bubbleItemSnap = null;
      if (idx >= 0 && idx < bubbleEditItems.length && snap) bubbleEditItems[idx] = snap;
    } catch (err) {}
    closeBubbleItem();
    renderBubbleFirst();
    renderBubbleMore();
  }
  function bubbleItemSave() {
    showConfirm('保存该泡泡内容?', function () {
      var it = bubbleEditTarget();
      if (it) {
        it.kind = 'custom';
        if (!it.modules) it.modules = [];
      }
      bubbleItemSnap = null;
      closeBubbleItem();
      renderBubbleFirst();
      renderBubbleMore();
    });
  }
  function bubbleItemResetToDefault() {
    showConfirm('恢复该泡泡为默认内容(与首次点击泡一致)?', function () {
      var it = bubbleEditTarget();
      if (it) {
        var mods = [];
        try {
          var src = null;
          if (bubbleCfg && Array.isArray(bubbleCfg.items) && bubbleCfg.items.length) {
            var f0 = bubbleCfg.items[0];
            if (f0 && !bubbleIsChoice(f0) && Array.isArray(f0.modules)) src = f0;
          }
          if (!src && BUBBLE_DEFAULT_ITEMS && BUBBLE_DEFAULT_ITEMS.length) {
            var d0 = BUBBLE_DEFAULT_ITEMS[0];
            if (d0 && !bubbleIsChoice(d0) && Array.isArray(d0.modules)) src = d0;
          }
          if (src) mods = JSON.parse(JSON.stringify(src.modules));
        } catch (err) {}
        it.kind = 'custom';
        it.modules = mods;
      }
      renderBubblePv();
    });
  }
  bubbleMask = document.createElement('div');
  bubbleMask.className = 'dshwv-bubmask';
  bubbleMask.style.display = 'none';
  var bubbleCard = document.createElement('div');
  bubbleCard.className = 'dshwv-bubcard';
  var bubbleTitle = document.createElement('div');
  bubbleTitle.className = 'dshwv-bubtitle';
  bubbleTitle.textContent = '自定义泡泡';
  bubbleCard.appendChild(bubbleTitle);
  var bubbleSecFirst = document.createElement('div');
  bubbleSecFirst.className = 'dshwv-bubsec dshwv-bubsec-first';
  bubbleSecFirst.textContent = '首次点击弹出内容';
  bubbleCard.appendChild(bubbleSecFirst);
  var bubbleFirstRow = document.createElement('div');
  bubbleFirstRow.className = 'dshwv-bubrow';
  bubbleFirstChipEl = document.createElement('div');
  bubbleFirstChipEl.className = 'dshwv-bubchip';
  bubbleFirstChipEl.title = '游戏时钟与逻辑帧';
  bubbleFirstRow.appendChild(bubbleFirstChipEl);
  bubbleCard.appendChild(bubbleFirstRow);
  var bubbleSecMore = document.createElement('div');
  bubbleSecMore.className = 'dshwv-bubsec';
  bubbleSecMore.textContent = '再次点击弹出内容';
  bubbleCard.appendChild(bubbleSecMore);
  bubbleMoreListEl = document.createElement('div');
  bubbleMoreListEl.addEventListener('dragover', function (e) {
    try {
      if (e.target && e.target.closest && e.target.closest('.dshwv-bubrow-drag')) return;
      e.preventDefault();
    } catch (err) {}
  });
  bubbleMoreListEl.addEventListener('drop', function (e) {
    try {
      if (e.target && e.target.closest && e.target.closest('.dshwv-bubrow-drag')) return;
      e.preventDefault();
      bubbleDropToEnd();
    } catch (err) {}
  });
  bubbleCard.appendChild(bubbleMoreListEl);
  var bubbleAddBtn = document.createElement('button');
  bubbleAddBtn.type = 'button';
  bubbleAddBtn.className = 'dshwv-bubadd';
  bubbleAddBtn.textContent = '+ 添加泡泡(点完上一个后显示下一个)';
  bubbleAddBtn.addEventListener('click', bubbleAddMore);
  bubbleCard.appendChild(bubbleAddBtn);
  var frameLibRow = document.createElement('div');
  frameLibRow.className = 'dshwv-bubsec';
  frameLibRow.style.cssText =
    'display:flex;align-items:center;gap:6px;flex-wrap:wrap;color:#503735;border-top:1px solid rgba(108,73,63,.22);margin-top:8px;padding-top:8px';
  var frameLibBtn = document.createElement('button');
  frameLibBtn.type = 'button';
  frameLibBtn.className = 'dshwv-roleimport dshwv-frameanchor dshwv-framebtn ledger-disclosure';
  frameLibBtn.setAttribute('aria-expanded', 'false');
  frameLibBtn.style.cssText = 'flex:1 1 auto;position:relative;text-align:center;min-width:0;padding-right:22px';
  var frameLibBtnText = document.createElement('span');
  frameLibBtnText.className = 'dshwv-framebtntext';
  frameLibBtn.appendChild(frameLibBtnText);
  frameLibBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    frameLibToggle();
  });
  frameLibRow.appendChild(frameLibBtn);
  var frameLibMenu = document.createElement('div');
  frameLibMenu.className = 'dshwv-rgbmenu dshwv-framemenu';
  frameLibRow.appendChild(frameLibMenu);
  bubbleCard.appendChild(frameLibRow);
  function frameLibSetLabel(txt) {
    try {
      var s = String(txt == null ? '' : txt);
      if (frameLibBtnText) {
        frameLibBtnText.textContent = s;
        return;
      }
      if (frameLibBtn) frameLibBtn.textContent = s;
    } catch (err) {}
  }
  try {
    frameLibSetLabel(frameLibLabelText());
  } catch (err) {}
  try {
    frameLibBtn.title = '选择保底泡泡框（点一下展开）';
  } catch (err) {}
  var frameLibOpen = false;
  function frameLibLabelText() {
    var f = framesNow();
    var cur = frameById(f.defaultFrameId) || frameBuiltin();
    return '泡泡框（保底）：' + cur.name;
  }
  function frameLibRefresh() {
    try {
      frameLibSetLabel(frameLibLabelText());
    } catch (err) {}
  }
  var frameLibNewId = '';
  function frameLibToggle(force) {
    frameLibOpen = force === void 0 ? !frameLibOpen : !!force;
    try {
      if (frameLibOpen) {
        frameLibBuild();
        frameMenuSetOpen(frameLibMenu, frameLibBtn);
      } else frameMenuSetClosed(frameLibMenu);
    } catch (err) {}
  }
  var frameMenuOpenEl = null;
  var frameMenuCloseTimers = {};
  function frameMenuSetOpen(menu, anchor) {
    try {
      if (!menu) return;
      try {
        if (frameMenuCloseTimers[menu.__dshwKey || '']) {
          clearTimeout(frameMenuCloseTimers[menu.__dshwKey || '']);
          delete frameMenuCloseTimers[menu.__dshwKey || ''];
        }
      } catch (e0) {}
      try {
        menu.classList.remove('dshwv-rgbclosing');
      } catch (e1) {}
      if (frameMenuOpenEl && frameMenuOpenEl !== menu) frameMenuSetClosed(frameMenuOpenEl);
      frameMenuOpenEl = menu;
      dshwDropOpen(menu, anchor);
      anchor.setAttribute('aria-expanded', 'true');
    } catch (err) {}
  }
  function frameMenuSetClosed(menu) {
    try {
      if (menu && menu.classList && menu.classList.contains('dshwv-rgbopen')) {
        var key = menu.__dshwKey || (menu.__dshwKey = 'm' + Math.random().toString(36).slice(2, 8));
        menu.classList.add('dshwv-rgbclosing');
        try {
          if (frameMenuCloseTimers[key]) clearTimeout(frameMenuCloseTimers[key]);
        } catch (e1) {}
        frameMenuCloseTimers[key] = setTimeout(function () {
          try {
            menu.classList.remove('dshwv-rgbclosing');
            menu.classList.remove('dshwv-rgbopen');
          } catch (e2) {}
          try {
            delete frameMenuCloseTimers[key];
          } catch (e3) {}
        }, 150);
      } else
        try {
          if (menu) menu.classList.remove('dshwv-rgbopen');
        } catch (err) {}
    } catch (err) {}
    if (frameMenuOpenEl === menu) frameMenuOpenEl = null;
    try {
      if (menu === frameLibMenu) {
        frameLibOpen = false;
        frameLibBtn.setAttribute('aria-expanded', 'false');
      }
    } catch (err) {}
    try {
      if (menu === frameStepMenu) {
        frameStepOpen = false;
        frameStepBtn.setAttribute('aria-expanded', 'false');
      }
    } catch (err) {}
  }
  function frameMenuCloseAll() {
    if (frameMenuOpenEl) frameMenuSetClosed(frameMenuOpenEl);
  }
  try {
    if (!runtimeFlags.__dshwFrameMenuBound) {
      runtimeFlags.__dshwFrameMenuBound = true;
      lifetime.listen(document, 
        'pointerdown',
        function (e) {
          if (!frameMenuOpenEl) return;
          try {
            if (
              e.target &&
              e.target.closest &&
              (e.target.closest('.dshwv-framemenu') ||
                e.target.closest('.dshwv-frameanchor') ||
                e.target.closest('.dshwv-confirmmask') ||
                e.target.closest('.dshwv-confirmwin') ||
                e.target.closest('.dshwv-cropmask'))
            )
              return;
          } catch (err) {}
          frameMenuCloseAll();
        },
        true
      );
      lifetime.listen(window, 'resize', frameMenuCloseAll);
      lifetime.listen(document, 'scroll', frameMenuCloseAll, true);
    }
  } catch (err) {}
  function frameIconSvg(kind) {
    var P = {
      pin: '<path d="M9 3h6v2h-1v5l2 2v2h-4v6l-1 1-1-1v-6H6v-2l2-2V5H7V3z"/>',
      edit: '<path d="M4 17.2V20h2.8L17 9.8 14.2 7 4 17.2zM19.7 7.3a1 1 0 0 0 0-1.4l-1.6-1.6a1 1 0 0 0-1.4 0L15.3 5.7 18.1 8.5l1.6-1.2z"/>',
      copy: '<path d="M8 3h9a2 2 0 0 1 2 2v9h-2V5H8V3zM5 7h9a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2z"/>',
      del: '<path d="M9 3h6l1 2h4v2H4V5h4l1-2zM6 9h12l-1 12H7L6 9z"/>'
    };
    return (
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">' +
      (P[kind] || '') +
      '</svg>'
    );
  }
  function frameIconBtn(kind, title, onClick, disabled) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'dshwv-ficonbtn' + (disabled ? ' dshwv-ficonbtn-off' : '');
    b.title = title;
    b.innerHTML = frameIconSvg(kind);
    if (!disabled)
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        onClick();
      });
    return b;
  }
  function framesRefsOf(frameId) {
    var n = 0;
    try {
      var want = String(frameId || '');
      for (var i = 0; i < bubbleEditItems.length; i++) {
        var st = bubbleEditItems[i];
        if (!st) continue;
        if (String(st.frameId || '') === want) {
          n++;
          continue;
        }
        var opts = bubbleChoiceOptions(st);
        for (var j = 0; j < opts.length; j++) {
          var o = opts[j] || {};
          if (String(o.frameId || '') === want) {
            n++;
            continue;
          }
          if (o.item && String(o.item.frameId || '') === want) n++;
        }
      }
    } catch (err) {}
    return n;
  }
  function framesScrubDanglingRefs(items) {
    var fixed = 0;
    try {
      var ids = framesNow().frames.map(function (x) {
        return x.id;
      });
      var fixOne = function (obj) {
        if (!obj || typeof obj !== 'object') return;
        if (obj.frameId && ids.indexOf(String(obj.frameId)) < 0) {
          delete obj.frameId;
          fixed++;
        }
      };
      for (var i = 0; i < (items || []).length; i++) {
        var st = items[i];
        if (!st) continue;
        fixOne(st);
        var opts = bubbleChoiceOptions(st);
        for (var j = 0; j < opts.length; j++) {
          fixOne(opts[j]);
          if (opts[j] && opts[j].item) fixOne(opts[j].item);
        }
      }
    } catch (err) {}
    return fixed;
  }
  function frameLibBuild() {
    try {
      var flipBefore = [];
      try {
        var oldCards = frameLibMenu.querySelectorAll ? frameLibMenu.querySelectorAll('.dshwv-fcard') : [];
        for (var fi = 0; fi < oldCards.length; fi++) {
          var oc = oldCards[fi];
          if (!oc || !oc.getAttribute || !oc.getBoundingClientRect) continue;
          var ofid = String(oc.getAttribute('data-fid') || '');
          if (!ofid) continue;
          var orc = oc.getBoundingClientRect();
          if (!orc) continue;
          flipBefore.push({
            id: ofid,
            x: orc.left,
            y: orc.top
          });
        }
      } catch (err) {}
      frameLibMenu.innerHTML = '';
      var f = framesNow();
      var add0 = document.createElement('div');
      add0.className = 'dshwv-fadd';
      add0.textContent = '＋';
      add0.title = '新建泡泡框';
      add0.addEventListener('click', function (e) {
        try {
          e.stopPropagation();
        } catch (err) {}
        openFrameEditor('new', null);
      });
      frameLibMenu.appendChild(add0);
      var grid = document.createElement('div');
      grid.className = 'dshwv-fgrid';
      frameLibMenu.appendChild(grid);
      f.frames.forEach(function (frame) {
        var row = document.createElement('div');
        row.className =
          'dshwv-fcard' +
          (frame.id === f.defaultFrameId ? ' dshwv-fcard-on' : '') +
          (frame.id === frameLibNewId ? ' dshwv-fcard-new' : '');
        row.title = frame.name + (frame.builtin ? '（内置，只读）' : '');
        try {
          row.setAttribute('data-fid', frame.id);
        } catch (err) {}
        var th = document.createElement('span');
        th.className = 'dshwv-fthumb';
        th.innerHTML = frameThumbMarkup(frame, null);
        row.appendChild(th);
        var nm = document.createElement('span');
        nm.className = 'dshwv-fcardname';
        nm.textContent = frame.name + (frame.builtin ? '' : frame.pinned > 0 ? ' 📌' : '');
        nm.title = frame.builtin ? '内置保底框（只读，可复制）' : '置顶序号 ' + (frame.pinned || 0);
        row.appendChild(nm);
        var foot = document.createElement('div');
        foot.className = 'dshwv-fcardfoot';
        row.appendChild(foot);
        var acts = document.createElement('span');
        acts.className = 'dshwv-facts';
        foot.appendChild(acts);
        row.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          f.defaultFrameId = frame.id;
          bubbleFrames = f;
          frameLibRefresh();
          frameInvalidateApplied();
          frameLibToggle(false);
        });
        acts.appendChild(
          frameIconBtn(
            'pin',
            frame.builtin ? '内置框固定排最后，不可置顶' : '置顶（只影响列表排序）',
            function () {
              try {
                var maxP = 0;
                f.frames.forEach(function (x) {
                  if (x.pinned > maxP) maxP = x.pinned;
                });
                frame.pinned = frame.pinned > 0 ? 0 : maxP + 1;
                var sorted = framesNorm(f.frames, f.defaultFrameId);
                bubbleFrames = sorted;
                frameLibRefresh();
                frameLibBuild();
              } catch (err) {}
            },
            frame.builtin
          )
        );
        acts.appendChild(
          frameIconBtn(
            'edit',
            frame.builtin ? '内置框只读：请先「复制」再改' : '编辑这个泡泡框',
            function () {
              openFrameEditor('edit', frame.id);
            },
            frame.builtin
          )
        );
        acts.appendChild(
          frameIconBtn('copy', '复制成一个新的框（可再编辑）', function () {
            try {
              var copy = frameNormOne(JSON.parse(JSON.stringify(frame)), f.frames.length);
              copy.id = 'frame_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
              copy.name = (frame.name + ' 副本').slice(0, 24);
              copy.builtin = false;
              copy.createdAt = Date.now();
              copy.pinned = 0;
              if (frame.builtin === true || frame.id === BUILTIN_FRAME_ID) copy.safe = frameLegacySafe();
              f.frames.push(copy);
              var sorted = framesNorm(f.frames, f.defaultFrameId);
              bubbleFrames = sorted;
              frameLibNewId = copy.id;
              frameLibRefresh();
              frameLibBuild();
            } catch (err) {}
          })
        );
        acts.appendChild(
          frameIconBtn(
            'del',
            frame.builtin ? '内置保底框不可删除' : '删除这个框（二次确认）',
            function () {
              try {
                var refs = framesRefsOf(frame.id);
                var tip =
                  '删除泡泡框「' +
                  frame.name +
                  '」?' +
                  (refs > 0 ? '\n它正被 ' + refs + ' 处「第 n 次点击」使用 —— 保存时会自动改回保底框。' : '');
                showConfirm(
                  tip,
                  function () {
                    try {
                      f.frames = f.frames.filter(function (x) {
                        return x.id !== frame.id;
                      });
                      if (f.defaultFrameId === frame.id) f.defaultFrameId = BUILTIN_FRAME_ID;
                      bubbleFrames = framesNorm(f.frames, f.defaultFrameId);
                      frameLibRefresh();
                      frameLibBuild();
                      frameInvalidateApplied();
                      if (refs > 0)
                        try {
                          dshwvToast('已删除；保存后相关泡泡会改回保底框', 'ok');
                        } catch (err) {}
                    } catch (err) {}
                  },
                  '删除'
                );
              } catch (err) {}
            },
            frame.builtin
          )
        );
        grid.appendChild(row);
      });
      try {
        var newCards = frameLibMenu.querySelectorAll ? frameLibMenu.querySelectorAll('.dshwv-fcard') : [];
        for (var ni = 0; ni < newCards.length; ni++) {
          var nc = newCards[ni];
          if (!nc || !nc.getAttribute || !nc.getBoundingClientRect) continue;
          var nfid = String(nc.getAttribute('data-fid') || '');
          var was = null;
          for (var bi = 0; bi < flipBefore.length; bi++)
            if (flipBefore[bi].id === nfid) {
              was = flipBefore[bi];
              break;
            }
          if (!was) continue;
          var nrc = nc.getBoundingClientRect();
          var dx = was.x - nrc.left;
          var dy = was.y - nrc.top;
          if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) continue;
          nc.style.transition = 'none';
          nc.style.transform = 'translate(' + frameR2(dx) + 'px,' + frameR2(dy) + 'px)';
          (function (node) {
            try {
              node.offsetWidth;
              node.style.transition = 'transform .22s ease';
              node.style.transform = 'none';
            } catch (err) {}
          })(nc);
        }
      } catch (err) {}
      frameLibRefresh();
    } catch (err) {}
  }
  var bubbleTapAdvRow = document.createElement('div');
  bubbleTapAdvRow.className = 'dshwv-bubsec';
  bubbleTapAdvRow.style.display = 'flex';
  bubbleTapAdvRow.style.alignItems = 'center';
  bubbleTapAdvRow.style.flexWrap = 'wrap';
  bubbleTapAdvRow.style.gap = '4px 6px';
  bubbleTapAdvRow.style.color = '#503735';
  var bubbleTapAdvChk = document.createElement('input');
  bubbleTapAdvChk.type = 'checkbox';
  bubbleTapAdvChk.setAttribute('role', 'switch');
  bubbleTapAdvChk.className = 'dshwv-check';
  bubbleTapAdvChk.id = 'dshwv-tapadv';
  bubbleTapAdvChk.title = '';
  var bubbleTapAdvLab = document.createElement('label');
  bubbleTapAdvLab.setAttribute('for', 'dshwv-tapadv');
  bubbleTapAdvLab.style.cursor = 'pointer';
  bubbleTapAdvLab.style.fontSize = '12px';
  bubbleTapAdvLab.textContent = '点按角色推进泡泡队列';
  var bubbleTapAdvAsk = dshwvAskDot(
    '关闭（默认）：<b>点角色</b>＝回到第 1 个泡泡（点泡泡才是往后推进）。<br><br>开启：<b>点一下角色 = 往后推进一项</b>（不再回到首次点击泡泡）；走到最后一项再点＝收起泡泡。'
  );
  bubbleTapAdvAsk.style.marginLeft = '0';
  bubbleTapAdvAsk.style.marginRight = '0';
  bubbleTapAdvAsk.title = '';
  bubbleTapAdvRow.appendChild(bubbleTapAdvChk);
  bubbleTapAdvRow.appendChild(bubbleTapAdvLab);
  bubbleTapAdvRow.appendChild(bubbleTapAdvAsk);
  bubbleCard.appendChild(bubbleTapAdvRow);
  var bubbleBtns = document.createElement('div');
  bubbleBtns.className = 'dshwv-bubbtns';
  function bubbleBtn(label, cls, fn) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'dshwv-bubbtn ' + cls;
    b.textContent = label;
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      fn();
    });
    return b;
  }
  bubbleBtns.appendChild(
    bubbleBtn('取消', 'dshwv-bubbtn-no', function () {
      var leave = function () {
        bubbleEditorRestoreFrames();
        closeBubbleEditor();
      };
      if (bubbleEditorDirty()) showConfirm('放弃未保存的更改?', leave);
      else leave();
    })
  );
  bubbleBtns.appendChild(bubbleBtn('重置', 'dshwv-bubbtn-no', bubbleEditorReset));
  bubbleBtns.appendChild(bubbleBtn('保存', 'dshwv-bubbtn-ok', bubbleEditorSave));
  bubbleCard.appendChild(bubbleBtns);
  bubbleMask.appendChild(bubbleCard);
  dshwBodyAppend(bubbleMask);
  bubbleItemMask = document.createElement('div');
  bubbleItemMask.className = 'dshwv-bubmask';
  bubbleItemMask.style.display = 'none';
  var bubbleItemCard = document.createElement('div');
  bubbleItemCard.className = 'dshwv-bubcard';
  bubbleItemTitleEl = document.createElement('div');
  bubbleItemTitleEl.className = 'dshwv-bubtitle';
  bubbleItemCard.appendChild(bubbleItemTitleEl);
  bubbleItemSideEl = document.createElement('div');
  bubbleItemSideEl.className = 'dshwv-sidebar';
  bubbleItemSideEl.style.display = 'none';
  bubbleItemCard.appendChild(bubbleItemSideEl);
  var bubbleSecPal = document.createElement('div');
  bubbleSecPal.className = 'dshwv-bubsec dshwv-bubsec-first dshwv-bubsec-withq';
  bubbleSecPal.textContent = '可选模块';
  bubbleSecPal.insertBefore(
    dshwvAskDot(
      '<div class="dshwv-help-title">可选模块 &amp; 泡泡内容预览</div><div>点击「可选模块」即可加入泡泡;桌面端也可直接拖到下方泡泡框。</div><div class="dshwv-help-section">同一行模块并排显示(≤6 个):</div><div>· 拖模块块到某行左/右边缘 = 并入该行</div><div>· 拖到某行上/下 = 另起一行(拖回本行上下 = 拆行)</div><div>· 拖 ⠿ 手柄 = 整行排序</div><div class="dshwv-help-note">手机端:长按约 0.4 秒进入拖动</div>'
    ),
    bubbleSecPal.firstChild
  );
  bubbleItemCard.appendChild(bubbleSecPal);
  bubblePalEl = document.createElement('div');
  bubblePalEl.className = 'dshwv-bubpal';
  bubbleItemCard.appendChild(bubblePalEl);
  var frameStepRow = document.createElement('div');
  frameStepRow.className = 'dshwv-bubsec';
  frameStepRow.style.cssText = 'display:flex;align-items:center;gap:6px;flex-wrap:wrap;color:#503735';
  var frameStepBtn = document.createElement('button');
  frameStepBtn.type = 'button';
  frameStepBtn.className = 'dshwv-roleimport dshwv-frameanchor dshwv-framebtn ledger-disclosure';
  frameStepBtn.setAttribute('aria-expanded', 'false');
  frameStepBtn.style.cssText = 'flex:1 1 auto;position:relative;text-align:center;min-width:0;padding-right:22px';
  var frameStepBtnText = document.createElement('span');
  frameStepBtnText.className = 'dshwv-framebtntext';
  frameStepBtn.appendChild(frameStepBtnText);
  frameStepBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    frameStepToggle();
  });
  frameStepRow.appendChild(frameStepBtn);
  var frameStepMenu = document.createElement('div');
  frameStepMenu.className = 'dshwv-rgbmenu dshwv-framemenu';
  frameStepRow.appendChild(frameStepMenu);
  bubbleItemCard.appendChild(frameStepRow);
  var frameStepOpen = false;
  function frameStepHost() {
    try {
      var step = bubbleEditItems[bubbleEditItemIdx];
      if (!step) return null;
      if (bubbleIsChoice(step)) {
        var opts = bubbleChoiceOptions(step);
        var o = opts[bubbleEditSide === 0 || bubbleEditSide === 1 ? bubbleEditSide : 0];
        return o || null;
      }
      return step;
    } catch (err) {
      return null;
    }
  }
  function frameStepCurrent() {
    var host = frameStepHost();
    var id = host && host.frameId ? String(host.frameId) : '';
    return id ? frameById(id) : null;
  }
  function frameStepRefresh() {
    try {
      var f = frameStepCurrent();
      var txt =
        '泡泡框：' +
        (f ? f.name : '跟随保底（' + (frameById(framesNow().defaultFrameId) || frameBuiltin()).name + '）');
      if (frameStepBtnText) frameStepBtnText.textContent = txt;
      else frameStepBtn.textContent = txt;
      try {
        frameStepBtn.title = txt;
      } catch (err) {}
    } catch (err) {}
  }
  function frameStepSet(id) {
    try {
      var host = frameStepHost();
      if (!host) return;
      if (id) host.frameId = id;
      else delete host.frameId;
      if (host.item && typeof host.item === 'object')
        if (id) host.item.frameId = id;
        else delete host.item.frameId;
      frameStepRefresh();
      try {
        if (typeof renderBubblePv === 'function') renderBubblePv();
      } catch (err) {}
    } catch (err) {}
  }
  function frameStepToggle(force) {
    frameStepOpen = force === void 0 ? !frameStepOpen : !!force;
    try {
      if (!frameStepOpen) {
        frameMenuSetClosed(frameStepMenu);
        return;
      }
      frameStepMenu.innerHTML = '';
      var host = frameStepHost();
      var curId = host && host.frameId ? String(host.frameId) : '';
      var grid2 = document.createElement('div');
      grid2.className = 'dshwv-fgrid';
      frameStepMenu.appendChild(grid2);
      function stepCard(frame, label, onPick, isFollow) {
        var card = document.createElement('div');
        card.className = 'dshwv-fcard' + ((isFollow ? !curId : frame && frame.id === curId) ? ' dshwv-fcard-on' : '');
        card.title = label;
        var th = document.createElement('span');
        th.className = 'dshwv-fthumb';
        th.innerHTML = frameThumbMarkup(frame || frameBuiltin(), null);
        card.appendChild(th);
        var nm = document.createElement('span');
        nm.className = 'dshwv-fcardname';
        nm.textContent = label;
        card.appendChild(nm);
        card.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          onPick();
          frameStepToggle(false);
        });
        grid2.appendChild(card);
      }
      stepCard(
        frameById(framesNow().defaultFrameId) || frameBuiltin(),
        '跟随保底框',
        function () {
          frameStepSet('');
        },
        true
      );
      framesNow().frames.forEach(function (frame) {
        stepCard(
          frame,
          frame.name + (frame.builtin ? '（内置）' : ''),
          function () {
            frameStepSet(frame.id);
          },
          false
        );
      });
      frameMenuSetOpen(frameStepMenu, frameStepBtn);
      frameStepRefresh();
    } catch (err) {}
  }
  var bubbleSecPv = document.createElement('div');
  bubbleSecPv.className = 'dshwv-bubsec';
  bubbleSecPv.textContent = '泡泡内容预览';
  bubbleItemCard.appendChild(bubbleSecPv);
  bubblePvEl = document.createElement('div');
  bubblePvEl.className = 'dshwv-bubpvbox';
  bubblePvEl.addEventListener('dragover', function (e) {
    try {
      if (e.target && e.target.closest && e.target.closest('.dshwv-pvrow')) return;
      e.preventDefault();
    } catch (err) {}
  });
  bubblePvEl.addEventListener('drop', function (e) {
    try {
      if (e.target && e.target.closest && e.target.closest('.dshwv-pvrow')) return;
      e.preventDefault();
      if (bubbleRowDragIdx !== null && bubbleRowDragIdx !== void 0) {
        var fr = bubbleRowDragIdx;
        bubbleRowDragIdx = null;
        bubblePvMoveRowEnd(fr);
        return;
      }
      if (bubbleModDrag) {
        var mdd = bubbleModDrag;
        bubbleModDrag = null;
        bubblePvDropBlockEnd(mdd.ri, mdd.mi);
        return;
      }
      var key = bubbleDragKey;
      if (!key) return;
      bubbleDragKey = null;
      if (key === 'image') {
        bubblePickImageToAdd();
        return;
      }
      if (key === 'wizard') {
        bubbleModuleWizard();
        return;
      }
      var m = bubblePaletteModule(key);
      if (m) bubbleModuleAdd(m);
    } catch (err) {}
  });
  bubbleItemCard.appendChild(bubblePvEl);
  var bubblePvPrevEl = document.createElement('div');
  bubblePvPrevEl.className = 'dshwv-bubprev';
  bubbleItemCard.appendChild(bubblePvPrevEl);
  var bubbleItemBtns = document.createElement('div');
  bubbleItemBtns.className = 'dshwv-bubbtns';
  bubbleItemBtns.appendChild(
    bubbleBtn('取消', 'dshwv-bubbtn-no', function () {
      showConfirm('放弃该泡泡的未保存修改?', function () {
        bubbleItemDiscard();
      });
    })
  );
  bubbleItemBtns.appendChild(bubbleBtn('恢复默认', 'dshwv-bubbtn-no', bubbleItemResetToDefault));
  bubbleItemBtns.appendChild(bubbleBtn('保存', 'dshwv-bubbtn-ok', bubbleItemSave));
  bubbleItemCard.appendChild(bubbleItemBtns);
  bubbleItemMask.appendChild(bubbleItemCard);
  dshwBodyAppend(bubbleItemMask);
  var moduleMask = null;
  var moduleEditRef = null;
  var moduleOnSave = null;
  var moduleEditNew = false;
  var moduleTitleEl = null;
  var moduleBodyEl = null;
  var moduleColorEl = null;
  var moduleSizeEl = null;
  var moduleImgSelect = null;
  var moduleImgPreviewEl = null;
  var bubbleImgList = [];
  function loadBubbleImgs(cb) {
    try {
      petRequest('/api/pet/bubble-imgs.json', {
        cache: 'no-store'
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.images)) {
            bubbleImgList = d.images;
            if (cb) cb();
          }
        })
        .catch(function () {});
    } catch (err) {}
  }
  function bubbleUploadImg(file, cb) {
    try {
      var fr = new FileReader();
      fr.onload = function () {
        var data = String(fr.result || '');
        if (data.indexOf('data:image/png;base64,') !== 0 && data.indexOf('data:image/gif;base64,') !== 0) {
          if (cb) cb(false);
          return;
        }
        petRequest('/api/pet/bubble-img-upload.json', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            action: 'upload',
            name: file.name || '',
            data: data
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.images)) {
              bubbleImgList = d.images;
              if (cb) cb(true);
            } else if (cb) cb(false);
          })
          .catch(function () {
            if (cb) cb(false);
          });
      };
      fr.onerror = function () {
        if (cb) cb(false);
      };
      fr.readAsDataURL(file);
    } catch (err) {
      if (cb) cb(false);
    }
  }
  var bubbleRgbOpenMenu = null;
  var bubbleFontOpenMenu = null;
  var bubbleColorOpenMenu = null;
  function visibleTopZ() {
    var top = 20500;
    var getters = [
      function () {
        return bubbleMask;
      },
      function () {
        return bubbleItemMask;
      },
      function () {
        return moduleMask;
      },
      function () {
        return moduleNamePromptMask;
      },
      function () {
        return cropMask;
      },
      function () {
        return gifMask;
      },
      function () {
        return audioCropMask;
      },
      function () {
        return audioEditMask;
      },
      function () {
        return resMaskEl;
      },
      function () {
        return confirmMask;
      },
      function () {
        return snapMask;
      },
      function () {
        return qeditEl;
      },
      function () {
        return dshwvTplHelpEl;
      },
      function () {
        return dshwvHintEl;
      },
      function () {
        return null;
      },
      function () {
        return frameEditMask;
      }
    ];
    function eff(el) {
      try {
        if (!el) return 0;
        if (el.style && el.style.display === 'none') return 0;
        var s = el.style ? el.style.zIndex || '' : '';
        if (!s) {
          var cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
          if (cs) s = cs.zIndex;
        }
        var n = parseFloat(s);
        return isFinite(n) ? n : 0;
      } catch (err) {
        return 0;
      }
    }
    for (var i = 0; i < getters.length; i++) {
      var n = 0;
      try {
        n = eff(getters[i]());
      } catch (err) {
        n = 0;
      }
      if (n > top) top = n;
    }
    try {
      var extra = dshwExtraMasks || [];
      for (var k = 0; k < extra.length; k++) {
        var n2 = 0;
        try {
          n2 = eff(extra[k]);
        } catch (err) {
          n2 = 0;
        }
        if (n2 > top) top = n2;
      }
    } catch (err) {}
    return top;
  }
  var dshwExtraMasks = [];
  try {
    window.dshwRegisterMask = function (el) {
      try {
        if (!el || dshwExtraMasks.indexOf(el) >= 0) return function () {};
        dshwExtraMasks.push(el);
        return function () {
          try {
            var i = dshwExtraMasks.indexOf(el);
            if (i >= 0) dshwExtraMasks.splice(i, 1);
          } catch (err) {}
        };
      } catch (err) {
        return function () {};
      }
    };
  } catch (err) {}
  function dshwLayerUp(el, base) {
    var z = base;
    try {
      z = Math.max(base, Math.round(visibleTopZ()) + 10);
    } catch (err) {
      z = base;
    }
    try {
      if (el && el.style) el.style.zIndex = String(z);
    } catch (err) {}
    return el;
  }
  function whaleZClean() {
    if (moduleMask) moduleMask.style.zIndex = '';
    if (qeditEl) qeditEl.style.zIndex = '';
  }
  function dshwDropOpen(menuEl, anchorEl) {
    try {
      if (menuEl.parentNode !== document.body) dshwBodyAppend(menuEl);
      menuEl.style.position = 'fixed';
      menuEl.style.minWidth = '0px';
      menuEl.style.left = '0px';
      menuEl.style.top = '0px';
      menuEl.classList.add('dshwv-rgbopen');
      var r = anchorEl.getBoundingClientRect();
      var vp = viewport();
      var w = Math.max(20, Math.round(r.width));
      if (menuEl.classList && menuEl.classList.contains('dshwv-qcolmenu'))
        try {
          var rowHost = anchorEl && anchorEl.parentNode ? anchorEl.parentNode.parentNode : null;
          if (rowHost && rowHost.querySelector) {
            var swEl = rowHost.querySelector('.dshwv-qcolorhost');
            if (swEl && swEl.offsetWidth > 0) w = Math.max(w, Math.round(r.width + swEl.offsetWidth));
          }
        } catch (err) {}
      if (w > vp.w - 16) w = Math.max(20, vp.w - 16);
      menuEl.style.width = w + 'px';
      menuEl.style.maxWidth = 'none';
      var left = r.left;
      if (left + w > vp.w - 8) left = Math.max(8, vp.w - w - 8);
      menuEl.style.left = Math.round(left) + 'px';
      menuEl.style.top = Math.round(r.bottom + 2) + 'px';
      var vTop = 20500;
      try {
        vTop = visibleTopZ();
      } catch (err) {
        void reportDiagnostic('ui.asset_unavailable', err);
      }
      menuEl.style.zIndex = String(Math.max(26010, Math.round(vTop) + 10));
    } catch (err) {}
  }
  var bubbleSysFontList = [];
  var bubbleSysFontTried = false;
  function refreshSystemFonts(onDone) {
    if (bubbleSysFontTried) {
      if (onDone) onDone();
      return;
    }
    bubbleSysFontTried = true;
    if (!window.queryLocalFonts) {
      if (onDone) onDone();
      return;
    }
    try {
      window
        .queryLocalFonts()
        .then(function (list) {
          try {
            var seen = {};
            var out = [];
            if (list && list.length) {
              for (var i = 0; i < list.length; i++) {
                var fam = String((list[i] && list[i].family) || '');
                var lab = String((list[i] && (list[i].fullName || list[i].family)) || fam);
                if (!fam) continue;
                if (fam.indexOf('"') >= 0 || fam.indexOf(',') >= 0) continue;
                var key = fam.toLowerCase();
                if (seen[key]) continue;
                seen[key] = true;
                out.push({
                  v: '"' + fam + '"',
                  l: lab
                });
              }
              out.sort(function (a, b) {
                return a.l < b.l ? -1 : a.l > b.l ? 1 : 0;
              });
            }
            bubbleSysFontList = out;
          } catch (err) {}
          if (onDone) onDone();
        })
        .catch(function () {
          if (onDone) onDone();
        });
    } catch (err) {
      if (onDone) onDone();
    }
  }
  function bubbleFontEditRow(getVal, setVal) {
    var FONT_OPTIONS = [
      ['', '默认字体'],
      ['"Microsoft YaHei",sans-serif', '微软雅黑'],
      ['"PingFang SC","Microsoft YaHei",sans-serif', '苹方/雅黑'],
      ['DengXian,"Microsoft YaHei",sans-serif', '等线'],
      ['SimSun,serif', '宋体'],
      ['SimHei,sans-serif', '黑体'],
      ['KaiTi,serif', '楷体'],
      ['FangSong,serif', '仿宋'],
      ['STKaiti,KaiTi,serif', '华文楷体'],
      ['"Noto Sans SC",sans-serif', 'Noto Sans SC'],
      ['"Source Han Sans SC",sans-serif', '思源黑体'],
      ['"Segoe UI",sans-serif', 'Segoe UI'],
      ['Arial,Helvetica,sans-serif', 'Arial'],
      ['Helvetica,Arial,sans-serif', 'Helvetica'],
      ['Verdana,sans-serif', 'Verdana'],
      ['Tahoma,sans-serif', 'Tahoma'],
      ['"Trebuchet MS",sans-serif', 'Trebuchet MS'],
      ['"Times New Roman",serif', 'Times New Roman'],
      ['Georgia,serif', 'Georgia'],
      ['"Courier New",monospace', 'Courier New'],
      ['Consolas,monospace', 'Consolas'],
      ['Impact,fantasy', 'Impact'],
      ['"Comic Sans MS",cursive', 'Comic Sans MS']
    ];
    var row = document.createElement('div');
    row.className = 'dshwv-audiorow';
    var fl = document.createElement('span');
    fl.textContent = '字体';
    row.appendChild(fl);
    var box = document.createElement('div');
    box.className = 'dshwv-rgbwrap dshwv-fontwrap';
    var head = document.createElement('button');
    head.type = 'button';
    head.className = 'dshwv-rgbhead';
    head.title = '选择系统字体';
    box.appendChild(head);
    var menu = document.createElement('div');
    menu.className = 'dshwv-rgbmenu dshwv-fontmenu';
    function currentVal() {
      return getVal ? String(getVal() || '') : '';
    }
    function labelOf(v) {
      for (var i = 0; i < FONT_OPTIONS.length; i++) if (FONT_OPTIONS[i][0] === v) return FONT_OPTIONS[i][1];
      if (v) return String(v).slice(0, 14);
      return '默认字体';
    }
    function syncHead() {
      var v = currentVal();
      head.textContent = labelOf(v);
      head.style.fontFamily = v || '';
      head.title = '当前: ' + (v || '默认字体') + ';点击选择系统字体';
    }
    function optionList() {
      var list = [];
      var seen = {};
      for (var i = 0; i < FONT_OPTIONS.length; i++) {
        list.push(FONT_OPTIONS[i]);
        seen[FONT_OPTIONS[i][0]] = true;
      }
      for (var s = 0; s < bubbleSysFontList.length; s++)
        if (!seen[bubbleSysFontList[s].v]) {
          seen[bubbleSysFontList[s].v] = true;
          list.push([bubbleSysFontList[s].v, bubbleSysFontList[s].l]);
        }
      return list;
    }
    function fill() {
      menu.innerHTML = '';
      var cur = currentVal();
      var all = optionList();
      for (var i = 0; i < all.length; i++)
        (function (fv, flab) {
          var o = document.createElement('div');
          o.className = 'dshwv-rgbopt' + (fv === cur ? ' dshwv-rgbcur' : '');
          o.textContent = flab;
          o.style.fontFamily = fv || '';
          o.addEventListener('click', function () {
            if (setVal) setVal(fv);
            closeFontMenu();
            syncHead();
            fill();
          });
          menu.appendChild(o);
        })(all[i][0], all[i][1]);
    }
    box.appendChild(menu);
    function closeFontMenu() {
      menu.classList.remove('dshwv-rgbopen');
      bubbleFontOpenMenu = null;
    }
    head.addEventListener('click', function (e) {
      e.stopPropagation();
      if (bubbleFontOpenMenu === menu) {
        closeFontMenu();
        return;
      }
      if (bubbleFontOpenMenu) bubbleFontOpenMenu.classList.remove('dshwv-rgbopen');
      fill();
      bubbleFontOpenMenu = menu;
      dshwDropOpen(menu, head);
      refreshSystemFonts(function () {
        if (bubbleFontOpenMenu === menu && menu.classList.contains('dshwv-rgbopen')) {
          fill();
          dshwDropOpen(menu, head);
        }
      });
    });
    if (!runtimeFlags.__dshwFontDocBound) {
      runtimeFlags.__dshwFontDocBound = true;
      lifetime.listen(document, 
        'pointerdown',
        function (e) {
          if (!bubbleFontOpenMenu) return;
          try {
            if (
              e.target &&
              e.target.closest &&
              (e.target.closest('.dshwv-fontwrap') || e.target.closest('.dshwv-rgbmenu'))
            )
              return;
          } catch (err) {}
          bubbleFontOpenMenu.classList.remove('dshwv-rgbopen');
          bubbleFontOpenMenu = null;
        },
        true
      );
    }
    row.appendChild(box);
    syncHead();
    fill();
    return row;
  }
  function moduleTypeName(t) {
    return (
      {
        text: '文本',
        link: '超链接',
        random: '随机语句',
        image: '图片/动图',
        randimg: '随机图片'
      }[t] || '文本'
    );
  }
  function renderModuleEditor() {
    var m = moduleEditRef;
    if (m && false) {
      m.type = 'peak';
      if (!m.peakStyle) m.peakStyle = 'count';
    }
    if (moduleEditNew && m.type === 'text' && m.bold === void 0) m.bold = true;
    moduleColorEl = null;
    moduleSizeEl = null;
    moduleBodyEl.innerHTML = '';
    moduleTitleEl.textContent = (moduleEditNew ? '新增模块: ' : '编辑模块: ') + moduleTypeName(m.type, m);
    if (moduleEditNew) {
      var tr = document.createElement('div');
      tr.className = 'dshwv-audiorow';
      var tl = document.createElement('span');
      tl.textContent = '类型';
      tr.appendChild(tl);
      var tsel = document.createElement('select');
      tsel.className = 'dshwv-sound';
      var topts = [
        ['text', '文本'],
        ['random', '随机语句'],
        ['image', '图片/动图'],
        ['randimg', '随机图片']
      ];
      for (var ti2 = 0; ti2 < topts.length; ti2++) {
        var o2 = document.createElement('option');
        o2.value = topts[ti2][0];
        o2.textContent = topts[ti2][1];
        tsel.appendChild(o2);
      }
      tsel.value = m.type;
      tsel.addEventListener('change', function () {
        m.type = tsel.value;
        if (m.type === 'random' && !Array.isArray(m.lines)) m.lines = [];
        if (m.type === 'random' && m.bold === void 0) m.bold = true;
        if (m.type === 'text' && m.bold === void 0) m.bold = true;
        if (m.type === 'image' && !m.imgId) m.imgId = '';
        if (m.type === 'randimg') {
          if (!Array.isArray(m.imgs)) m.imgs = [];
          if (m.imgScale === void 0) m.imgScale = 1;
        }
        renderModuleEditor();
      });
      tr.appendChild(tsel);
      dshwCustSel(tsel);
      moduleBodyEl.appendChild(tr);
    }
    if (bubbleLib.length) {
      var lr2 = document.createElement('div');
      lr2.className = 'dshwv-bubsec';
      lr2.textContent = '从模块库载入';
      moduleBodyEl.appendChild(lr2);
      for (var li3 = 0; li3 < bubbleLib.length; li3++)
        (function (lb) {
          var lrow = document.createElement('div');
          lrow.className = 'dshwv-bublibrow';
          var lbtn = document.createElement('button');
          lbtn.type = 'button';
          lbtn.className = 'dshwv-bubnewbtn';
          lbtn.textContent = lb.name;
          lbtn.title = '将该模块配置载入当前编辑';
          lbtn.addEventListener('click', function () {
            var c = bubbleCloneModule(lb.module);
            var oldKeys = Object.keys(m);
            for (var kk = 0; kk < oldKeys.length; kk++)
              try {
                delete m[oldKeys[kk]];
              } catch (err) {}
            var nk = Object.keys(c);
            for (var j2 = 0; j2 < nk.length; j2++) m[nk[j2]] = c[nk[j2]];
            moduleColorEl = null;
            moduleSizeEl = null;
            renderModuleEditor();
          });
          lrow.appendChild(lbtn);
          var ldel = document.createElement('button');
          ldel.type = 'button';
          ldel.className = 'dshwv-bubmini';
          ldel.textContent = '✕';
          ldel.title = '从模块库删除';
          ldel.addEventListener('click', function () {
            showConfirm('从模块库删除「' + lb.name + '」?', function () {
              bubbleLibDel(lb.id);
              renderModuleEditor();
              if (bubblePalEl) renderBubblePal();
            });
          });
          lrow.appendChild(ldel);
          moduleBodyEl.appendChild(lrow);
        })(bubbleLib[li3]);
    }
    if (m.type === 'text') {
      var ti = document.createElement('input');
      ti.type = 'text';
      ti.className = 'dshwv-cropname';
      ti.maxLength = 60;
      ti.value = m.text || '';
      ti.placeholder = '文本内容';
      ti.addEventListener('input', function () {
        m.text = ti.value || ' ';
      });
      moduleBodyEl.appendChild(ti);
    } else if (m.type === 'random') {
      var hint = document.createElement('div');
      hint.className = 'dshwv-linehead';
      var hw = document.createElement('span');
      hw.className = 'dshwv-lhw';
      hw.textContent = '权重';
      hint.appendChild(hw);
      var hc = document.createElement('span');
      hc.className = 'dshwv-lhc';
      hc.textContent = '内容';
      hint.appendChild(hc);
      var ho = document.createElement('span');
      ho.className = 'dshwv-lho';
      ho.textContent = '操作';
      hint.appendChild(ho);
      moduleBodyEl.appendChild(hint);
      if (!Array.isArray(m.lines)) m.lines = [];
      var listEl = document.createElement('div');
      listEl.className = 'dshwv-listbox';
      listEl.style.maxHeight = '240px';
      listEl.style.overflowY = 'auto';
      listEl.style.paddingRight = '2px';
      moduleBodyEl.appendChild(listEl);
      function renderLines() {
        listEl.innerHTML = '';
        hint.style.display = m.lines.length ? 'flex' : 'none';
        for (var i = 0; i < m.lines.length; i++)
          (function (idx) {
            var l = m.lines[idx];
            if (!l) return;
            var wrap = document.createElement('div');
            wrap.className = 'dshwv-linerow';
            var lr = document.createElement('div');
            lr.className = 'dshwv-audiorow';
            var wt = document.createElement('input');
            wt.type = 'number';
            wt.min = '1';
            wt.max = '99';
            wt.className = 'dshwv-linew';
            wt.value = String(l.w || 1);
            wt.title = '权重';
            wt.addEventListener('input', function () {
              l.w = Math.max(1, Math.round(Number(wt.value) || 1));
            });
            lr.appendChild(wt);
            var tx = document.createElement('input');
            tx.type = 'text';
            tx.className = 'dshwv-linetx';
            tx.value = l.t;
            tx.placeholder = '句子';
            tx.addEventListener('input', function () {
              l.t = tx.value || ' ';
            });
            lr.appendChild(tx);
            for (const offset of [-1, 1]) {
              const target = idx + offset;
              const move = document.createElement('button');
              move.type = 'button';
              move.className = 'dshwv-bubmini';
              move.textContent = offset < 0 ? '↑' : '↓';
              move.title = offset < 0 ? '上移该句' : '下移该句';
              move.setAttribute('aria-label', move.title);
              move.disabled = target < 0 || target >= m.lines.length;
              move.onclick = () => {
                m.lines.splice(target, 0, m.lines.splice(idx, 1)[0]);
                renderLines();
                listEl.children[target].querySelector('.dshwv-linetx').focus();
              };
              lr.appendChild(move);
            }
            var ed = document.createElement('button');
            ed.type = 'button';
            ed.className = 'dshwv-bubmini';
            ed.textContent = '✎';
            ed.title = '该句悬浮样式编辑(句子/字号/字体/颜色/字形)';
            ed.addEventListener('click', function (e) {
              e.stopPropagation();
              openQuickSentenceEditor(l, m, tx, ed);
            });
            lr.appendChild(ed);
            var cp = document.createElement('button');
            cp.type = 'button';
            cp.className = 'dshwv-bubmini';
            cp.textContent = '⧉';
            cp.title = '复制该行(含样式)';
            cp.addEventListener('click', function () {
              m.lines.splice(idx + 1, 0, JSON.parse(JSON.stringify(l)));
              renderLines();
            });
            lr.appendChild(cp);
            var del = document.createElement('button');
            del.type = 'button';
            del.className = 'dshwv-linedel';
            del.textContent = '✕';
            del.title = '删除该句';
            del.addEventListener('click', function () {
              m.lines.splice(idx, 1);
              renderLines();
            });
            lr.appendChild(del);
            wrap.appendChild(lr);
            listEl.appendChild(wrap);
          })(i);
      }
      renderLines();
      var addL = document.createElement('button');
      addL.type = 'button';
      addL.className = 'dshwv-addline';
      addL.textContent = '+ 添加语句';
      addL.addEventListener('click', function () {
        m.lines.push({
          t: '新句子',
          w: 1
        });
        renderLines();
      });
      moduleBodyEl.appendChild(addL);
    } else if (m.type === 'image') {
      moduleImgSelect = document.createElement('select');
      moduleImgSelect.className = 'dshwv-sound';
      moduleBodyEl.appendChild(moduleImgSelect);
      moduleImgDrop = dshwCustSel(moduleImgSelect);
      moduleImgPreviewEl = document.createElement('img');
      moduleImgPreviewEl.className = 'dshwv-bubimgprev';
      moduleImgPreviewEl.alt = '';
      moduleBodyEl.appendChild(moduleImgPreviewEl);
      function fillImgSel() {
        moduleImgSelect.innerHTML = '';
        var opt0 = document.createElement('option');
        opt0.value = '';
        opt0.textContent = '— 选择泡泡图库图片 —';
        moduleImgSelect.appendChild(opt0);
        for (var i = 0; i < bubbleImgList.length; i++) {
          var o = document.createElement('option');
          o.value = bubbleImgList[i].id;
          o.textContent = bubbleImgList[i].name;
          moduleImgSelect.appendChild(o);
        }
        if (m.imgId) moduleImgSelect.value = m.imgId;
        moduleImgSelect.dispatchEvent(new Event('change'));
        if (moduleImgDrop) moduleImgDrop.refresh();
      }
      moduleImgSelect.addEventListener('change', function () {
        m.imgId = moduleImgSelect.value;
        if (m.imgId) {
          moduleImgPreviewEl.src = '/api/pet/bubble-img.png?id=' + encodeURIComponent(m.imgId);
          moduleImgPreviewEl.style.display = 'block';
        } else moduleImgPreviewEl.style.display = 'none';
      });
      var fileInput = document.createElement('input');
      fileInput.type = 'file';
      fileInput.accept = 'image/png,image/gif';
      fileInput.style.display = 'none';
      var upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'dshwv-snapbtn dshwv-snapbtn-no';
      upBtn.textContent = '上传图片(png/gif)';
      upBtn.addEventListener('click', function () {
        fileInput.click();
      });
      fileInput.addEventListener('change', function () {
        var f = fileInput.files && fileInput.files[0];
        if (!f) return;
        bubbleUploadImg(f, function (ok) {
          if (ok) fillImgSel();
          fileInput.value = '';
        });
      });
      var upRow = document.createElement('div');
      upRow.className = 'dshwv-uproll';
      upRow.appendChild(upBtn);
      upRow.appendChild(fileInput);
      moduleBodyEl.appendChild(upRow);
      var scRow = document.createElement('div');
      scRow.className = 'dshwv-audiorow';
      var scL = document.createElement('span');
      scL.textContent = '显示大小';
      scRow.appendChild(scL);
      var scInit = Number(m.imgScale);
      if (!isFinite(scInit) || scInit <= 0) scInit = 1;
      var scInp = document.createElement('input');
      scInp.type = 'range';
      scInp.min = '10';
      scInp.max = '100';
      scInp.step = '5';
      scInp.className = 'dshwv-cropzoom';
      scInp.style.flex = '1';
      scInp.value = String(Math.round(scInit * 100));
      scInp.addEventListener('input', function () {
        m.imgScale = Math.max(0.1, Math.min(1, Number(scInp.value) / 100));
        scVal.textContent = scInp.value + '%';
        try {
          if (moduleImgPreviewEl) moduleImgPreviewEl.style.maxWidth = Math.round(120 * m.imgScale) + 'px';
        } catch (err) {}
      });
      scRow.appendChild(scInp);
      var scVal = document.createElement('span');
      scVal.className = 'dshwv-volpct';
      scVal.textContent = scInp.value + '%';
      scRow.appendChild(scVal);
      moduleBodyEl.appendChild(scRow);
      try {
        if (moduleImgPreviewEl) moduleImgPreviewEl.style.maxWidth = Math.round(120 * scInit) + 'px';
      } catch (err) {}
      if (!bubbleImgList.length) loadBubbleImgs(fillImgSel);
      else fillImgSel();
    } else if (m.type === 'randimg') {
      var rhint = document.createElement('div');
      rhint.className = 'dshwv-linehead';
      var rhw = document.createElement('span');
      rhw.className = 'dshwv-lhw';
      rhw.textContent = '权重';
      rhint.appendChild(rhw);
      var rhc = document.createElement('span');
      rhc.className = 'dshwv-lhc';
      rhc.textContent = '图片';
      rhint.appendChild(rhc);
      var rho = document.createElement('span');
      rho.className = 'dshwv-lho';
      rho.textContent = '操作';
      rho.style.flex = '0 0 82px';
      rhint.appendChild(rho);
      moduleBodyEl.appendChild(rhint);
      if (!Array.isArray(m.imgs)) m.imgs = [];
      var rlistEl = document.createElement('div');
      rlistEl.className = 'dshwv-listbox';
      rlistEl.style.maxHeight = '240px';
      rlistEl.style.overflowY = 'auto';
      rlistEl.style.paddingRight = '2px';
      moduleBodyEl.appendChild(rlistEl);
      function renderImgItems() {
        try {
          dshwCustSelClose();
        } catch (err) {}
        rlistEl.innerHTML = '';
        rhint.style.display = m.imgs.length ? 'flex' : 'none';
        for (var ii = 0; ii < m.imgs.length; ii++)
          (function (idx2) {
            var it2 =
              m.imgs[idx2] ||
              (m.imgs[idx2] = {
                imgId: '',
                w: 1
              });
            var wrap2 = document.createElement('div');
            wrap2.className = 'dshwv-linerow';
            var lr2 = document.createElement('div');
            lr2.className = 'dshwv-audiorow';
            var wt2 = document.createElement('input');
            wt2.type = 'number';
            wt2.min = '1';
            wt2.max = '99';
            wt2.className = 'dshwv-linew';
            wt2.value = String(it2.w || 1);
            wt2.title = '权重(越大越容易被抽到)';
            wt2.addEventListener('input', function () {
              it2.w = Math.max(1, Math.round(Number(wt2.value) || 1));
            });
            lr2.appendChild(wt2);
            var sel2 = document.createElement('select');
            sel2.className = 'dshwv-sound';
            sel2.style.flex = '1 1 auto';
            sel2.style.minWidth = '0';
            var oo0 = document.createElement('option');
            oo0.value = '';
            oo0.textContent = '— 选择泡泡图库图片 —';
            sel2.appendChild(oo0);
            for (var bi2 = 0; bi2 < bubbleImgList.length; bi2++) {
              var ob2 = document.createElement('option');
              ob2.value = bubbleImgList[bi2].id;
              ob2.textContent = bubbleImgList[bi2].name || bubbleImgList[bi2].id;
              sel2.appendChild(ob2);
            }
            if (it2.imgId) sel2.value = it2.imgId;
            lr2.appendChild(sel2);
            dshwCustSel(sel2);
            var th2 = document.createElement('img');
            th2.className = 'dshwv-rimthumb';
            th2.alt = '';
            function syncTh2() {
              try {
                if (it2.imgId) th2.src = '/api/pet/bubble-img.png?id=' + encodeURIComponent(it2.imgId);
                else th2.removeAttribute('src');
                th2.style.display = 'block';
              } catch (err) {}
            }
            syncTh2();
            lr2.appendChild(th2);
            sel2.addEventListener('change', function () {
              it2.imgId = sel2.value;
              syncTh2();
            });
            var cp2 = document.createElement('button');
            cp2.type = 'button';
            cp2.className = 'dshwv-bubmini';
            cp2.textContent = '⧉';
            cp2.title = '复制该项';
            cp2.addEventListener('click', function () {
              m.imgs.splice(idx2 + 1, 0, {
                imgId: it2.imgId,
                w: it2.w
              });
              renderImgItems();
            });
            lr2.appendChild(cp2);
            var del2 = document.createElement('button');
            del2.type = 'button';
            del2.className = 'dshwv-linedel';
            del2.textContent = '✕';
            del2.title = '删除该图片';
            del2.addEventListener('click', function () {
              m.imgs.splice(idx2, 1);
              renderImgItems();
            });
            lr2.appendChild(del2);
            wrap2.appendChild(lr2);
            rlistEl.appendChild(wrap2);
          })(ii);
        if (!m.imgs.length) {
          var emptyImg = document.createElement('div');
          emptyImg.className = 'dshwv-resempty';
          emptyImg.textContent = '还没有图片:点「添加图片」从图库选,或「上传图片(png/gif)」直接加入';
          rlistEl.appendChild(emptyImg);
        }
      }
      renderImgItems();
      var addImgBtn = document.createElement('button');
      addImgBtn.type = 'button';
      addImgBtn.className = 'dshwv-addline';
      addImgBtn.textContent = '+ 添加图片(从图库选)';
      addImgBtn.addEventListener('click', function () {
        m.imgs.push({
          imgId: '',
          w: 1
        });
        renderImgItems();
      });
      moduleBodyEl.appendChild(addImgBtn);
      var upRow2 = document.createElement('div');
      upRow2.className = 'dshwv-uproll';
      var fileInput2 = document.createElement('input');
      fileInput2.type = 'file';
      fileInput2.accept = 'image/png,image/gif';
      fileInput2.style.display = 'none';
      var upBtn2 = document.createElement('button');
      upBtn2.type = 'button';
      upBtn2.className = 'dshwv-snapbtn dshwv-snapbtn-no';
      upBtn2.textContent = '上传图片(png/gif)';
      upBtn2.title = '上传后自动加入本随机图片列表(同时进入泡泡图库)';
      upBtn2.addEventListener('click', function () {
        fileInput2.click();
      });
      fileInput2.addEventListener('change', function () {
        var f2 = fileInput2.files && fileInput2.files[0];
        if (!f2) return;
        var before2 = {};
        for (var z2 = 0; z2 < bubbleImgList.length; z2++) before2[bubbleImgList[z2].id] = 1;
        bubbleUploadImg(f2, function (ok) {
          fileInput2.value = '';
          if (!ok) return;
          var newId2 = '';
          for (var z3 = 0; z3 < bubbleImgList.length; z3++)
            if (!before2[bubbleImgList[z3].id]) {
              newId2 = bubbleImgList[z3].id;
              break;
            }
          if (!newId2 && bubbleImgList.length) newId2 = bubbleImgList[bubbleImgList.length - 1].id;
          if (newId2)
            m.imgs.push({
              imgId: newId2,
              w: 1
            });
          renderImgItems();
        });
      });
      upRow2.appendChild(upBtn2);
      upRow2.appendChild(fileInput2);
      moduleBodyEl.appendChild(upRow2);
      var scRow2 = document.createElement('div');
      scRow2.className = 'dshwv-audiorow';
      var scL2 = document.createElement('span');
      scL2.textContent = '显示大小';
      scRow2.appendChild(scL2);
      var scInit2 = Number(m.imgScale);
      if (!isFinite(scInit2) || scInit2 <= 0) scInit2 = 1;
      var scInp2 = document.createElement('input');
      scInp2.type = 'range';
      scInp2.min = '10';
      scInp2.max = '100';
      scInp2.step = '5';
      scInp2.className = 'dshwv-cropzoom';
      scInp2.style.flex = '1';
      scInp2.value = String(Math.round(scInit2 * 100));
      var scVal2 = document.createElement('span');
      scVal2.className = 'dshwv-volpct';
      scVal2.textContent = scInp2.value + '%';
      scInp2.addEventListener('input', function () {
        m.imgScale = Math.max(0.1, Math.min(1, Number(scInp2.value) / 100));
        scVal2.textContent = scInp2.value + '%';
      });
      scRow2.appendChild(scInp2);
      scRow2.appendChild(scVal2);
      moduleBodyEl.appendChild(scRow2);
      if (!bubbleImgList.length) loadBubbleImgs(renderImgItems);
    }
    if (!bubbleIsImgMod(m) && m.type !== 'random') {
      var isPeak = false;
      var sec = document.createElement('div');
      sec.className = 'dshwv-bubsec';
      sec.textContent = '样式';
      moduleBodyEl.appendChild(sec);
      moduleBodyEl.appendChild(
        bubbleFontEditRow(
          function () {
            return m.fontFamily || '';
          },
          function (v) {
            m.fontFamily = v || '';
          }
        )
      );
      var sizeRow = document.createElement('div');
      sizeRow.className = 'dshwv-audiorow';
      var sl = document.createElement('span');
      sl.textContent = '字号';
      sizeRow.appendChild(sl);
      moduleSizeEl = document.createElement('input');
      moduleSizeEl.type = 'range';
      moduleSizeEl.min = '1';
      moduleSizeEl.max = '50';
      moduleSizeEl.step = '1';
      moduleSizeEl.className = 'dshwv-cropzoom';
      moduleSizeEl.value = String(m.size || 6);
      sizeRow.appendChild(moduleSizeEl);
      var sizeNum = document.createElement('span');
      sizeNum.className = 'dshwv-volpct';
      sizeNum.textContent = String(m.size || 6);
      moduleSizeEl.addEventListener('input', function () {
        m.size = moduleSizeEl.valueAsNumber;
        sizeNum.textContent = moduleSizeEl.value;
      });
      sizeRow.appendChild(sizeNum);
      moduleBodyEl.appendChild(sizeRow);
      var glyphRow = document.createElement('div');
      glyphRow.className = 'dshwv-audiorow';
      function glyphBox(label, key) {
        var lab = document.createElement('label');
        lab.style.display = 'inline-flex';
        lab.style.alignItems = 'center';
        lab.style.gap = '3px';
        lab.style.marginRight = '10px';
        var cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.setAttribute('role', 'switch');
        cb.checked = !!m[key];
        cb.addEventListener('change', function () {
          m[key] = cb.checked;
        });
        var tx = document.createElement('span');
        tx.textContent = label;
        lab.appendChild(cb);
        lab.appendChild(tx);
        return lab;
      }
      glyphRow.appendChild(glyphBox('加粗', 'bold'));
      glyphRow.appendChild(glyphBox('斜体', 'italic'));
      glyphRow.appendChild(glyphBox('下划线', 'ul'));
      moduleBodyEl.appendChild(glyphRow);
      if (!isPeak) {
        var w3cc = qColorSelectBuild(m.rgb ? m.rgb : 'solid', function (v) {
          if (v === 'solid') {
            m.rgb = '';
            if (!m.color) m.color = '#503735';
          } else {
            m.rgb = v;
            m.color = '';
          }
          var mode2 = v === 'solid' ? 'solid' : v;
          w3cc.sync(mode2, m.color, function (hex) {
            m.color = hex;
          });
        });
        moduleBodyEl.appendChild(w3cc.row);
        w3cc.sync(m.rgb ? m.rgb : 'solid', m.color || '#503735', function (hex) {
          m.color = hex;
        });
      }
      if (!isPeak) {
        var bgCur = m.bgRgb ? m.bgRgb : m.bg ? 'solid' : 'none';
        var bgcc = qColorSelectBuild(
          bgCur,
          function (v) {
            if (v === 'none') {
              m.bgRgb = '';
              m.bg = '';
            } else if (v === 'solid') {
              m.bgRgb = '';
              if (!m.bg) m.bg = '#f5e7d9';
            } else {
              m.bgRgb = v;
              m.bg = '';
            }
            bgcc.sync(v === 'none' ? 'none' : v, m.bg, function (hex) {
              m.bg = hex;
            });
          },
          {
            label: '底色',
            defaultHex: '#f5e7d9',
            defaultText: '默认',
            allowNone: true
          }
        );
        moduleBodyEl.appendChild(bgcc.row);
        bgcc.sync(bgCur, m.bg || '#f5e7d9', function (hex) {
          m.bg = hex;
        });
      }
    }
  }
  var moduleNamePromptModule = null;
  function openModuleNamePrompt(m) {
    try {
      moduleNamePromptModule = m || moduleEditRef || null;
      moduleNameInput.value = '';
      showEditor(moduleNamePromptMask);
      setTimeout(function () {
        try {
          moduleNameInput.focus();
        } catch (err) {}
      }, 30);
    } catch (err) {}
  }
  function closeModuleNamePrompt() {
    hideEditor(moduleNamePromptMask);
    moduleNamePromptModule = null;
  }
  function saveModuleNamePrompt() {
    var m = moduleNamePromptModule || moduleEditRef;
    if (!m) {
      closeModuleNamePrompt();
      return;
    }
    bubbleLibAdd(moduleNameInput.value, m);
    moduleNameInput.value = '';
    closeModuleNamePrompt();
    if (bubblePalEl) renderBubblePal();
  }
  function openModuleEditor(m, onSave, isNew) {
    try {
      whaleZClean();
      moduleEditRef = m;
      moduleOnSave = onSave || null;
      moduleEditNew = !!isNew;
      renderModuleEditor();
      dshwLayerUp(moduleMask, 20500);
      showEditor(moduleMask);
    } catch (err) {}
  }
  function closeModuleEditor(saved) {
    try {
      if (saved && moduleEditRef) {
        if (moduleColorEl)
          moduleEditRef.color = moduleColorEl.value === '#503735' && !moduleEditRef.color ? '' : moduleColorEl.value;
        if (moduleSizeEl) moduleEditRef.size = Math.max(1, Math.min(50, Math.round(Number(moduleSizeEl.value) || 6)));
        if (moduleEditRef.type === 'image' && !moduleEditRef.imgId) {
          showConfirm('请先选择或上传一张图片', function () {});
          return;
        }
        if (moduleEditRef.type === 'randimg') {
          var anyImg2 = false;
          var arr2 = Array.isArray(moduleEditRef.imgs) ? moduleEditRef.imgs : [];
          for (var qi2 = 0; qi2 < arr2.length; qi2++)
            if (arr2[qi2] && arr2[qi2].imgId) {
              anyImg2 = true;
              break;
            }
          if (!anyImg2) {
            showConfirm('随机图片还没有图片:请先「添加图片」或「上传图片」', function () {});
            return;
          }
        }
        if (moduleOnSave) moduleOnSave(moduleEditRef);
      }
      hideEditor(moduleMask);
      moduleEditRef = null;
      moduleOnSave = null;
      moduleEditNew = false;
    } catch (err) {
      hideEditor(moduleMask);
    }
  }
  moduleMask = document.createElement('div');
  moduleMask.className = 'dshwv-bubmask';
  moduleMask.style.display = 'none';
  var moduleCard = document.createElement('div');
  moduleCard.className = 'dshwv-bubcard';
  moduleTitleEl = document.createElement('div');
  moduleTitleEl.className = 'dshwv-bubtitle';
  moduleCard.appendChild(moduleTitleEl);
  moduleBodyEl = document.createElement('div');
  moduleCard.appendChild(moduleBodyEl);
  var moduleBtns = document.createElement('div');
  moduleBtns.className = 'dshwv-bubbtns';
  moduleBtns.appendChild(
    bubbleBtn('取消', 'dshwv-bubbtn-no', function () {
      closeModuleEditor(false);
    })
  );
  var saveAsBtn = document.createElement('button');
  saveAsBtn.type = 'button';
  saveAsBtn.className = 'dshwv-bubbtn dshwv-bubbtn-no';
  saveAsBtn.textContent = '另存';
  saveAsBtn.title = '另存为可选模块:把当前模块存入模块库,可在任意泡泡里复用';
  saveAsBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    openModuleNamePrompt(moduleEditRef);
  });
  moduleBtns.appendChild(saveAsBtn);
  moduleBtns.appendChild(
    bubbleBtn('保存', 'dshwv-bubbtn-ok', function () {
      closeModuleEditor(true);
    })
  );
  moduleCard.appendChild(moduleBtns);
  moduleMask.appendChild(moduleCard);
  dshwBodyAppend(moduleMask);
  var moduleNamePromptMask = document.createElement('div');
  moduleNamePromptMask.className = 'dshwv-confirmmask';
  moduleNamePromptMask.style.display = 'none';
  var moduleNamePromptCard = document.createElement('div');
  moduleNamePromptCard.className = 'dshwv-audiowin';
  var moduleNamePromptTitle = document.createElement('div');
  moduleNamePromptTitle.className = 'dshwv-audiotitle';
  moduleNamePromptTitle.textContent = '存为可选模块';
  moduleNamePromptCard.appendChild(moduleNamePromptTitle);
  var moduleNameInput = document.createElement('input');
  moduleNameInput.type = 'text';
  moduleNameInput.className = 'dshwv-audionameinput';
  moduleNameInput.maxLength = 20;
  moduleNameInput.placeholder = '模块名称(留空自动编号)';
  moduleNamePromptCard.appendChild(moduleNameInput);
  var moduleNameBtns = document.createElement('div');
  moduleNameBtns.className = 'dshwv-cropbtns';
  var moduleNameCancel = document.createElement('button');
  moduleNameCancel.type = 'button';
  moduleNameCancel.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  moduleNameCancel.textContent = '取消';
  moduleNameCancel.addEventListener('click', closeModuleNamePrompt);
  var moduleNameOk = document.createElement('button');
  moduleNameOk.type = 'button';
  moduleNameOk.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  moduleNameOk.textContent = '保存';
  moduleNameOk.addEventListener('click', saveModuleNamePrompt);
  moduleNameBtns.appendChild(moduleNameCancel);
  moduleNameBtns.appendChild(moduleNameOk);
  moduleNamePromptCard.appendChild(moduleNameBtns);
  moduleNamePromptMask.appendChild(moduleNamePromptCard);
  dshwBodyAppend(moduleNamePromptMask);
  moduleNameInput.addEventListener('keydown', function (e) {
    try {
      if (e.key === 'Enter') saveModuleNamePrompt();
      else if (e.key === 'Escape') closeModuleNamePrompt();
    } catch (err) {}
  });
  var CROP_BOX = 260;
  var cropMask = document.createElement('div');
  cropMask.className = 'dshwv-cropmask';
  cropMask.style.display = 'none';
  var cropCard = document.createElement('div');
  cropCard.className = 'dshwv-cropwin';
  var cropTitle = document.createElement('div');
  cropTitle.className = 'dshwv-croptitle';
  cropTitle.textContent = '裁剪角色图片';
  var cropBox = document.createElement('div');
  cropBox.className = 'dshwv-cropbox';
  var cropCanvas = document.createElement('canvas');
  cropCanvas.width = CROP_BOX;
  cropCanvas.height = CROP_BOX;
  cropBox.appendChild(cropCanvas);
  var cropZoom = document.createElement('input');
  cropZoom.type = 'range';
  cropZoom.min = '0.3';
  cropZoom.max = '3';
  cropZoom.step = '0.01';
  cropZoom.value = '1';
  cropZoom.className = 'dshwv-cropzoom';
  var cropZoomWrap = document.createElement('div');
  cropZoomWrap.className = 'dshwv-cropctrl';
  var cropZoomLabel = document.createElement('span');
  cropZoomLabel.className = 'dshwv-croplabel';
  cropZoomLabel.textContent = '缩放';
  var cropZoomNum = document.createElement('input');
  cropZoomNum.type = 'number';
  cropZoomNum.min = '30';
  cropZoomNum.max = '300';
  cropZoomNum.step = '1';
  cropZoomNum.value = '100';
  cropZoomNum.className = 'dshwv-cropnum';
  cropZoomWrap.appendChild(cropZoomLabel);
  cropZoomWrap.appendChild(cropZoom);
  cropZoomWrap.appendChild(cropZoomNum);
  var cropNameInput = document.createElement('input');
  cropNameInput.type = 'text';
  cropNameInput.className = 'dshwv-cropname';
  cropNameInput.maxLength = 16;
  cropNameInput.placeholder = '角色名称';
  var cropAngleWrap = document.createElement('div');
  cropAngleWrap.className = 'dshwv-cropctrl';
  var cropAngleLabel = document.createElement('span');
  cropAngleLabel.className = 'dshwv-croplabel';
  cropAngleLabel.textContent = '旋转';
  var cropFlipHBtn = document.createElement('button');
  cropFlipHBtn.type = 'button';
  cropFlipHBtn.className = 'dshwv-cropflip';
  cropFlipHBtn.textContent = '⇋';
  cropFlipHBtn.title = '水平翻转';
  var cropFlipVBtn = document.createElement('button');
  cropFlipVBtn.type = 'button';
  cropFlipVBtn.className = 'dshwv-cropflip';
  cropFlipVBtn.textContent = '⇅';
  cropFlipVBtn.title = '垂直翻转';
  var cropAngle = document.createElement('input');
  cropAngle.type = 'range';
  cropAngle.min = '-360';
  cropAngle.max = '360';
  cropAngle.step = '1';
  cropAngle.value = '0';
  cropAngle.className = 'dshwv-cropzoom';
  var cropAngleNum = document.createElement('input');
  cropAngleNum.type = 'number';
  cropAngleNum.min = '-360';
  cropAngleNum.max = '360';
  cropAngleNum.step = '1';
  cropAngleNum.value = '0';
  cropAngleNum.className = 'dshwv-cropnum';
  cropAngleWrap.appendChild(cropAngleLabel);
  cropAngleWrap.appendChild(cropFlipHBtn);
  cropAngleWrap.appendChild(cropFlipVBtn);
  cropAngleWrap.appendChild(cropAngle);
  cropAngleWrap.appendChild(cropAngleNum);
  var cropBtns = document.createElement('div');
  cropBtns.className = 'dshwv-cropbtns';
  var cropCancelBtn = document.createElement('button');
  cropCancelBtn.type = 'button';
  cropCancelBtn.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  cropCancelBtn.textContent = '取消';
  var cropResetBtn = document.createElement('button');
  cropResetBtn.type = 'button';
  cropResetBtn.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  cropResetBtn.textContent = '重置';
  cropResetBtn.title = '重置缩放、旋转和位置';
  var cropOkBtn = document.createElement('button');
  cropOkBtn.type = 'button';
  cropOkBtn.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  cropOkBtn.textContent = '确认';
  cropBtns.appendChild(cropCancelBtn);
  cropBtns.appendChild(cropResetBtn);
  cropBtns.appendChild(cropOkBtn);
  cropCard.appendChild(cropTitle);
  cropCard.appendChild(cropBox);
  cropCard.appendChild(cropNameInput);
  cropCard.appendChild(cropZoomWrap);
  cropCard.appendChild(cropAngleWrap);
  cropCard.appendChild(cropBtns);
  cropMask.appendChild(cropCard);
  dshwBodyAppend(cropMask);
  cropBox.addEventListener('pointerdown', onCropDown);
  cropBox.addEventListener('pointermove', onCropMove);
  cropBox.addEventListener('pointerup', onCropUp);
  cropBox.addEventListener('pointercancel', onCropUp);
  cropBox.addEventListener('pointerleave', onCropUp);
  cropBox.addEventListener('wheel', onCropWheel, {
    passive: false
  });
  cropAngle.addEventListener('input', function () {
    if (cropState) {
      cropState.rotation = clampAngle(Number(cropAngle.value));
      cropAngleNum.value = String(cropState.rotation);
      positionCrop();
    }
  });
  cropAngleNum.addEventListener('input', function () {
    if (cropState) {
      var v = Math.round(Number(cropAngleNum.value));
      if (!isFinite(v)) v = 0;
      cropState.rotation = clampAngle(v);
      cropAngle.value = String(cropState.rotation);
      positionCrop();
    }
  });
  cropAngleNum.addEventListener('change', function () {
    if (cropState) cropAngleNum.value = String(cropState.rotation);
  });
  cropZoom.addEventListener('input', function () {
    if (cropState) {
      cropState.zoom = Number(cropZoom.value);
      cropZoomNum.value = String(Math.round(cropState.zoom * 100));
      positionCrop();
    }
  });
  cropZoomNum.addEventListener('input', function () {
    if (cropState) {
      var pct = Number(cropZoomNum.value);
      if (!isFinite(pct)) pct = 100;
      cropState.zoom = Math.min(3, Math.max(0.3, pct / 100));
      cropZoom.value = String(cropState.zoom);
      positionCrop();
    }
  });
  cropZoomNum.addEventListener('change', function () {
    if (cropState) cropZoomNum.value = String(Math.round(cropState.zoom * 100));
  });
  cropCancelBtn.addEventListener('click', function () {
    hideCropModal();
  });
  cropResetBtn.addEventListener('click', function () {
    resetCrop();
  });
  cropOkBtn.addEventListener('click', function () {
    confirmCrop();
  });
  cropFlipHBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    flipCrop('H');
  });
  cropFlipVBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    flipCrop('V');
  });
  var gifMask = document.createElement('div');
  gifMask.className = 'dshwv-gifmask';
  gifMask.style.display = 'none';
  var gifCard = document.createElement('div');
  gifCard.className = 'dshwv-gifwin';
  var gifTitle = document.createElement('div');
  gifTitle.className = 'dshwv-giftitle';
  gifTitle.textContent = '导入动图角色';
  var gifPreviewBox = document.createElement('div');
  gifPreviewBox.className = 'dshwv-gifpreview';
  var gifPreviewImg = document.createElement('img');
  gifPreviewImg.className = 'dshwv-gifpreviewimg';
  gifPreviewImg.alt = '动图预览';
  gifPreviewImg.draggable = false;
  gifPreviewBox.appendChild(gifPreviewImg);
  var gifHint = document.createElement('div');
  gifHint.className = 'dshwv-gifhint';
  gifHint.textContent = 'GIF 动图不支持裁剪，将按原始尺寸原样导入';
  var gifNameInput = document.createElement('input');
  gifNameInput.type = 'text';
  gifNameInput.className = 'dshwv-gifname';
  gifNameInput.maxLength = 16;
  gifNameInput.placeholder = '角色名称';
  var gifBtns = document.createElement('div');
  gifBtns.className = 'dshwv-cropbtns';
  var gifCancelBtn = document.createElement('button');
  gifCancelBtn.type = 'button';
  gifCancelBtn.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  gifCancelBtn.textContent = '取消';
  var gifOkBtn = document.createElement('button');
  gifOkBtn.type = 'button';
  gifOkBtn.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  gifOkBtn.textContent = '确认';
  gifBtns.appendChild(gifCancelBtn);
  gifBtns.appendChild(gifOkBtn);
  gifCard.appendChild(gifTitle);
  gifCard.appendChild(gifPreviewBox);
  gifCard.appendChild(gifHint);
  gifCard.appendChild(gifNameInput);
  gifCard.appendChild(gifBtns);
  gifMask.appendChild(gifCard);
  dshwBodyAppend(gifMask);
  gifCancelBtn.addEventListener('click', hideGifRoleModal);
  gifOkBtn.addEventListener('click', confirmGifRole);
  var gifRoleDataUrl = null;
  var gifRoleAnimType = 'gif';
  function openGifRoleModal(dataUrl, fileName, animType) {
    gifRoleDataUrl = dataUrl;
    gifRoleAnimType = animType === 'apng' ? 'apng' : 'gif';
    (fileName || '').replace(/.[^.]+$/, '');
    if (gifRoleAnimType === 'apng') {
      gifTitle.textContent = '导入 APNG 动图角色';
      gifHint.textContent = 'APNG 动图不支持裁剪，将按原始尺寸原样导入';
    } else {
      gifTitle.textContent = '导入 GIF 动图角色';
      gifHint.textContent = 'GIF 动图不支持裁剪，将按原始尺寸原样导入';
    }
    gifNameInput.value = '';
    gifPreviewImg.src = dataUrl;
    dshwLayerUp(gifMask, 2e4);
    showEditor(gifMask);
  }
  function hideGifRoleModal() {
    hideEditor(gifMask);
    gifRoleDataUrl = null;
    gifRoleAnimType = 'gif';
    gifPreviewImg.src = '';
  }
  function confirmGifRole() {
    try {
      var name = (gifNameInput.value || '').trim().slice(0, 16) || '新角色';
      if (!gifRoleDataUrl) {
        hideGifRoleModal();
        return;
      }
      petRequest(ROLE_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          name: name,
          image: gifRoleDataUrl,
          format: gifRoleAnimType
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.roles)) {
            roleList = d.roles;
            renderRolePanel();
            var newest = null;
            for (var i = 0; i < roleList.length; i++)
              if (roleList[i].id !== 'default' && (!newest || roleList[i].createdAt > newest.createdAt))
                newest = roleList[i];
            if (newest) applyRole(newest.id, newest.name, roleUrl(newest.id));
          }
        })
        .catch(function () {})
        .finally(function () {
          hideGifRoleModal();
        });
    } catch (err) {
      try {
        hideGifRoleModal();
      } catch (err2) {}
    }
  }
  var confirmMask = document.createElement('div');
  confirmMask.className = 'dshwv-confirmmask';
  confirmMask.style.display = 'none';
  var confirmCard = document.createElement('div');
  confirmCard.className = 'dshwv-confirmwin';
  var confirmText = document.createElement('div');
  confirmText.className = 'dshwv-confirmtext';
  var confirmBtns = document.createElement('div');
  confirmBtns.className = 'dshwv-confirmbtns';
  var confirmNoBtn = document.createElement('button');
  confirmNoBtn.type = 'button';
  confirmNoBtn.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  confirmNoBtn.textContent = '取消';
  var confirmYesBtn = document.createElement('button');
  confirmYesBtn.type = 'button';
  confirmYesBtn.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  confirmYesBtn.textContent = '删除';
  confirmBtns.appendChild(confirmNoBtn);
  confirmBtns.appendChild(confirmYesBtn);
  confirmCard.appendChild(confirmText);
  confirmCard.appendChild(confirmBtns);
  confirmMask.appendChild(confirmCard);
  dshwBodyAppend(confirmMask);
  confirmNoBtn.addEventListener('click', hideConfirm);
  confirmYesBtn.addEventListener('click', function () {
    var cb = confirmCb;
    hideConfirm();
    if (cb) cb();
  });
  var audioEditMask = document.createElement('div');
  audioEditMask.className = 'dshwv-audiomask';
  audioEditMask.style.display = 'none';
  var audioEditCard = document.createElement('div');
  audioEditCard.className = 'dshwv-audiowin';
  var audioEditTitle = document.createElement('div');
  audioEditTitle.className = 'dshwv-audiotitle';
  audioEditTitle.textContent = '音效组';
  var audioEditName = document.createElement('input');
  audioEditName.type = 'text';
  audioEditName.className = 'dshwv-audionameinput';
  audioEditName.maxLength = 20;
  audioEditName.placeholder = '预设名称';
  var audioEditPressRow = document.createElement('div');
  audioEditPressRow.className = 'dshwv-audiorow';
  var audioEditPressLabel = document.createElement('span');
  audioEditPressLabel.className = 'dshwv-audioslotlabel';
  audioEditPressLabel.textContent = '按压';
  var audioEditPressWrap = document.createElement('div');
  audioEditPressWrap.className = 'dshwv-slotwrap';
  var audioEditPressBtn = document.createElement('button');
  audioEditPressBtn.type = 'button';
  audioEditPressBtn.className = 'dshwv-slotbtn';
  audioEditPressBtn.textContent = '小黄鸭·按下';
  var audioEditPressPanel = document.createElement('div');
  audioEditPressPanel.className = 'dshwv-slotlist';
  audioEditPressWrap.appendChild(audioEditPressBtn);
  audioEditPressWrap.appendChild(audioEditPressPanel);
  var audioEditPressImport = document.createElement('button');
  audioEditPressImport.type = 'button';
  audioEditPressImport.className = 'dshwv-audiosmallimport';
  audioEditPressImport.textContent = '导入';
  audioEditPressImport.title = '导入并裁剪按压音';
  audioEditPressRow.appendChild(audioEditPressLabel);
  audioEditPressRow.appendChild(audioEditPressWrap);
  audioEditPressRow.appendChild(audioEditPressImport);
  var audioEditReleaseRow = document.createElement('div');
  audioEditReleaseRow.className = 'dshwv-audiorow';
  var audioEditReleaseLabel = document.createElement('span');
  audioEditReleaseLabel.className = 'dshwv-audioslotlabel';
  audioEditReleaseLabel.textContent = '松开';
  var audioEditReleaseWrap = document.createElement('div');
  audioEditReleaseWrap.className = 'dshwv-slotwrap';
  var audioEditReleaseBtn = document.createElement('button');
  audioEditReleaseBtn.type = 'button';
  audioEditReleaseBtn.className = 'dshwv-slotbtn';
  audioEditReleaseBtn.textContent = '小黄鸭·松开';
  var audioEditReleasePanel = document.createElement('div');
  audioEditReleasePanel.className = 'dshwv-slotlist';
  audioEditReleaseWrap.appendChild(audioEditReleaseBtn);
  audioEditReleaseWrap.appendChild(audioEditReleasePanel);
  var audioEditReleaseImport = document.createElement('button');
  audioEditReleaseImport.type = 'button';
  audioEditReleaseImport.className = 'dshwv-audiosmallimport';
  audioEditReleaseImport.textContent = '导入';
  audioEditReleaseImport.title = '导入并裁剪松开音';
  audioEditReleaseRow.appendChild(audioEditReleaseLabel);
  audioEditReleaseRow.appendChild(audioEditReleaseWrap);
  audioEditReleaseRow.appendChild(audioEditReleaseImport);
  var audioEditBtns = document.createElement('div');
  audioEditBtns.className = 'dshwv-cropbtns';
  var audioEditCancel = document.createElement('button');
  audioEditCancel.type = 'button';
  audioEditCancel.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  audioEditCancel.textContent = '取消';
  var audioEditPlay = document.createElement('button');
  audioEditPlay.type = 'button';
  audioEditPlay.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  audioEditPlay.textContent = '试听';
  audioEditPlay.title = '按住播放按压音，松开播放松开音（模拟点击挂件）';
  var audioEditSave = document.createElement('button');
  audioEditSave.type = 'button';
  audioEditSave.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  audioEditSave.textContent = '保存';
  audioEditBtns.appendChild(audioEditCancel);
  audioEditBtns.appendChild(audioEditPlay);
  audioEditBtns.appendChild(audioEditSave);
  audioEditCard.appendChild(audioEditTitle);
  audioEditCard.appendChild(audioEditName);
  audioEditCard.appendChild(audioEditPressRow);
  audioEditCard.appendChild(audioEditReleaseRow);
  audioEditCard.appendChild(audioEditBtns);
  audioEditMask.appendChild(audioEditCard);
  dshwBodyAppend(audioEditMask);
  audioEditCancel.addEventListener('click', hideAudioEditor);
  audioEditPlay.addEventListener('pointerdown', function (e) {
    e.stopPropagation();
    audioEditPreviewDown();
  });
  audioEditPlay.addEventListener('pointerup', function (e) {
    e.stopPropagation();
    audioEditPreviewUp();
  });
  audioEditPlay.addEventListener('pointercancel', audioEditPreviewUp);
  audioEditPlay.addEventListener('pointerleave', audioEditPreviewUp);
  audioEditSave.addEventListener('click', saveAudioGroup);
  audioEditMask.addEventListener('click', function (e) {
    if (e.target === audioEditMask || e.target === audioEditCard) closeAudioSlotPanels();
  });
  var audioCropMask = document.createElement('div');
  audioCropMask.className = 'dshwv-audiomask';
  audioCropMask.style.display = 'none';
  var audioCropCard = document.createElement('div');
  audioCropCard.className = 'dshwv-audiowin';
  var audioCropTitle = document.createElement('div');
  audioCropTitle.className = 'dshwv-audiotitle';
  audioCropTitle.textContent = '裁剪音频';
  var audioCropCanvas = document.createElement('canvas');
  audioCropCanvas.width = 300;
  audioCropCanvas.height = 120;
  audioCropCanvas.className = 'dshwv-audiocropcanvas';
  var audioCropStart = document.createElement('input');
  audioCropStart.type = 'range';
  audioCropStart.min = '0';
  audioCropStart.max = '100';
  audioCropStart.step = '0.001';
  audioCropStart.value = '0';
  audioCropStart.className = 'dshwv-cropzoom';
  var audioCropStartNum = document.createElement('input');
  audioCropStartNum.type = 'number';
  audioCropStartNum.min = '0';
  audioCropStartNum.step = '0.001';
  audioCropStartNum.value = '0';
  audioCropStartNum.className = 'dshwv-cropnum';
  audioCropStartNum.title = '起始时间（秒）';
  var audioCropStartRow = document.createElement('div');
  audioCropStartRow.className = 'dshwv-audiosliderrow';
  audioCropStartRow.appendChild(audioCropStart);
  audioCropStartRow.appendChild(audioCropStartNum);
  var audioCropEnd = document.createElement('input');
  audioCropEnd.type = 'range';
  audioCropEnd.min = '0';
  audioCropEnd.max = '100';
  audioCropEnd.step = '0.001';
  audioCropEnd.value = '100';
  audioCropEnd.className = 'dshwv-cropzoom';
  var audioCropEndNum = document.createElement('input');
  audioCropEndNum.type = 'number';
  audioCropEndNum.min = '0';
  audioCropEndNum.step = '0.001';
  audioCropEndNum.value = '0';
  audioCropEndNum.className = 'dshwv-cropnum';
  audioCropEndNum.title = '结束时间（秒）';
  var audioCropEndRow = document.createElement('div');
  audioCropEndRow.className = 'dshwv-audiosliderrow';
  audioCropEndRow.appendChild(audioCropEnd);
  audioCropEndRow.appendChild(audioCropEndNum);
  audioCropStart.style.display = 'none';
  audioCropEnd.style.display = 'none';
  var audioCropDual = document.createElement('div');
  audioCropDual.className = 'dshwv-dualrange';
  var audioCropDualTrack = document.createElement('div');
  audioCropDualTrack.className = 'dshwv-dualrange-track';
  var audioCropDualFill = document.createElement('div');
  audioCropDualFill.className = 'dshwv-dualrange-fill';
  var audioCropDualStart = document.createElement('div');
  audioCropDualStart.className = 'dshwv-dualrange-thumb';
  var audioCropDualEnd = document.createElement('div');
  audioCropDualEnd.className = 'dshwv-dualrange-thumb';
  audioCropDual.appendChild(audioCropDualTrack);
  audioCropDual.appendChild(audioCropDualFill);
  audioCropDual.appendChild(audioCropDualStart);
  audioCropDual.appendChild(audioCropDualEnd);
  var audioCropDualRow = document.createElement('div');
  audioCropDualRow.className = 'dshwv-audiosliderrow';
  audioCropDualRow.appendChild(audioCropStartNum);
  audioCropDualRow.appendChild(audioCropDual);
  audioCropDualRow.appendChild(audioCropEndNum);
  var audioCropZoomLabel = document.createElement('span');
  audioCropZoomLabel.className = 'dshwv-zoomlabel';
  audioCropZoomLabel.textContent = '缩放倍数';
  var audioCropZoomRange = document.createElement('input');
  audioCropZoomRange.type = 'range';
  audioCropZoomRange.min = '1';
  audioCropZoomRange.max = '50';
  audioCropZoomRange.step = '1';
  audioCropZoomRange.value = '1';
  audioCropZoomRange.className = 'dshwv-cropzoom';
  audioCropZoomRange.title = '波形放大倍数';
  var audioCropZoomNum = document.createElement('input');
  audioCropZoomNum.type = 'number';
  audioCropZoomNum.min = '1';
  audioCropZoomNum.max = '50';
  audioCropZoomNum.step = '1';
  audioCropZoomNum.value = '1';
  audioCropZoomNum.className = 'dshwv-cropnum';
  audioCropZoomNum.title = '放大倍数';
  var audioCropZoomRow = document.createElement('div');
  audioCropZoomRow.className = 'dshwv-audiosliderrow';
  audioCropZoomRow.appendChild(audioCropZoomLabel);
  audioCropZoomRow.appendChild(audioCropZoomRange);
  audioCropZoomRow.appendChild(audioCropZoomNum);
  var audioCropTime = document.createElement('div');
  audioCropTime.className = 'dshwv-audiotime';
  audioCropTime.textContent = '0.0s – 0.0s';
  var audioCropNameRow = document.createElement('div');
  audioCropNameRow.className = 'dshwv-audiosliderrow';
  audioCropNameRow.style.justifyContent = 'center';
  audioCropNameRow.style.margin = '2px 0';
  var audioCropName = document.createElement('input');
  audioCropName.type = 'text';
  audioCropName.maxLength = 30;
  audioCropName.placeholder = '音频片段名称';
  audioCropName.title = '裁剪后片段的名称（可改名，留空用源文件名）';
  audioCropName.style.cssText =
    'width:min(60%,240px);flex:0 1 auto;margin:0;text-align:center;border:1px solid rgba(108,73,63,.4);border-radius:6px;padding:2px 6px;font-size:12px;color:#503735;background:#fff;box-sizing:border-box';
  audioCropNameRow.appendChild(audioCropName);
  audioCropNameRow.style.marginBottom = '12px';
  function updateAudioCropOkState() {
    try {
      audioCropOk.disabled = false;
    } catch (err) {}
  }
  audioCropName.addEventListener('input', updateAudioCropOkState);
  var audioCropBtns = document.createElement('div');
  audioCropBtns.className = 'dshwv-cropbtns';
  var audioCropCancel = document.createElement('button');
  audioCropCancel.type = 'button';
  audioCropCancel.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  audioCropCancel.textContent = '取消';
  var audioCropPlay = document.createElement('button');
  audioCropPlay.type = 'button';
  audioCropPlay.className = 'dshwv-cropbtn dshwv-cropbtn-no';
  audioCropPlay.textContent = '试听';
  audioCropPlay.title = '试听裁剪后的片段';
  var audioCropOk = document.createElement('button');
  audioCropOk.type = 'button';
  audioCropOk.className = 'dshwv-cropbtn dshwv-cropbtn-ok';
  audioCropOk.textContent = '确认';
  audioCropOk.disabled = false;
  audioCropBtns.appendChild(audioCropCancel);
  audioCropBtns.appendChild(audioCropPlay);
  audioCropBtns.appendChild(audioCropOk);
  audioCropCard.appendChild(audioCropTitle);
  audioCropCard.appendChild(audioCropCanvas);
  audioCropCard.appendChild(audioCropDualRow);
  audioCropCard.appendChild(audioCropZoomRow);
  audioCropCard.appendChild(audioCropTime);
  audioCropCard.appendChild(audioCropNameRow);
  audioCropCard.appendChild(audioCropBtns);
  audioCropMask.appendChild(audioCropCard);
  dshwBodyAppend(audioCropMask);
  audioCropCancel.addEventListener('click', hideAudioCrop);
  audioCropOk.addEventListener('click', confirmAudioCrop);
  audioCropPlay.addEventListener('click', previewAudioCrop);
  audioCropStart.addEventListener('input', onAudioCropStartInput);
  audioCropEnd.addEventListener('input', onAudioCropEndInput);
  audioCropStartNum.addEventListener('input', onAudioCropStartNumInput);
  audioCropStartNum.addEventListener('change', onAudioCropStartNumChange);
  audioCropEndNum.addEventListener('input', onAudioCropEndNumInput);
  audioCropEndNum.addEventListener('change', onAudioCropEndNumChange);
  audioCropZoomRange.addEventListener('input', onAudioCropZoomInput);
  audioCropZoomNum.addEventListener('input', onAudioCropZoomNumInput);
  audioCropZoomNum.addEventListener('change', onAudioCropZoomNumChange);
  audioCropCanvas.addEventListener('wheel', onAudioCropWheel, {
    passive: false
  });
  audioCropCanvas.addEventListener('pointerdown', onAudioCropSelDown);
  audioCropCanvas.addEventListener('pointermove', onAudioCropSelMove);
  audioCropCanvas.addEventListener('pointerup', onAudioCropSelUp);
  audioCropCanvas.addEventListener('pointercancel', onAudioCropSelUp);
  audioCropDual.addEventListener('pointerdown', onAudioCropDualDown);
  audioCropDual.addEventListener('pointermove', onAudioCropDualMove);
  audioCropDual.addEventListener('pointerup', onAudioCropDualUp);
  audioCropDual.addEventListener('pointercancel', onAudioCropDualUp);
  var textBox = document.createElement('div');
  const petReadout = createClockReadout();
  const timelineClockView = petReadout.element;
  const workbenchButton = document.createElement('button');
  workbenchButton.type = 'button';
  workbenchButton.className = 'dshwv-clock-action';
  workbenchButton.textContent = '工作台';
  timelineClockView.append(workbenchButton);
  function drawTimelineClock() {
    if (timelineClockView.isConnected) petReadout.update(timelineClock);
  }
  function enterWorkbench(e) {
    e?.stopPropagation();
    closeMenu();
    hideBubble();
    openWorkbench?.(img);
  }
  workbenchButton.onclick = enterWorkbench;
  const about = bindPetAbout(menuBox, menuRootView, menuVerEl, () => legacyHost, {host:scopedHost, lifetime});
  menuBox.inert = true;
  menuBtn.setAttribute('aria-expanded', 'false');
  menuBox.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      e.stopPropagation();
      closeMenu();
      img.focus({
        preventScroll: true
      });
    }
  });
  img.tabIndex = 0;
  img.setAttribute('role', 'button');
  img.setAttribute('aria-label', '小微风，游戏时钟与工作台');
  menuBtn.setAttribute('aria-label', '桌宠设置');
  img.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      if (!e.repeat) whaleClick();
    }
    if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) {
      e.preventDefault();
      toggleMenu();
      menuBox.querySelector('button')?.focus();
    }
  });
  textBox.className = 'dshwv-text';
  var labelEl = document.createElement('div');
  labelEl.className = 'dshwv-label';
  labelEl.textContent = '游戏时钟';
  var amountEl = document.createElement('div');
  amountEl.className = 'dshwv-amount';
  var hintEl = document.createElement('div');
  hintEl.className = 'dshwv-hint';
  textBox.appendChild(labelEl);
  textBox.appendChild(amountEl);
  textBox.appendChild(hintEl);
  var bubbleBox = document.createElement('div');
  bubbleBox.className = 'dshwv-pop';
  var bubbleShapeBox = document.createElement('div');
  bubbleShapeBox.className = 'dshwv-shapewrap';
  try {
    bubbleShapeBox.innerHTML = frameSvgMarkup(resolveFrameForStep(null), null);
  } catch (err) {
    bubbleShapeBox.innerHTML = FRAME_CLASSIC_MARKUP;
  }
  bubbleBox.appendChild(bubbleShapeBox);
  var gifEl = document.createElement('img');
  gifEl.className = 'dshwv-gif';
  gifEl.alt = '';
  gifEl.draggable = false;
  bubbleBox.appendChild(gifEl);
  var gifFailed = false;
  gifEl.onerror = function () {
    gifFailed = true;
  };
  bubbleBox.appendChild(textBox);
  bubbleBox.addEventListener('click', function (e) {
    e.stopPropagation();
    if (!bubbleShown) return;
    bubbleNext();
  });
  var DESKTOP_TITLEBAR_FALLBACK = 44;
  function desktopTitlebarBottom() {
    var wco = null;
    try {
      wco = navigator.windowControlsOverlay;
    } catch (err) {
      wco = null;
    }
    if (!wco || wco.visible === false) return 0;
    try {
      if (typeof wco.getTitlebarAreaRect === 'function') {
        var r = wco.getTitlebarAreaRect();
        if (r && isFinite(r.y) && isFinite(r.height) && r.height > 0) return Math.max(0, Math.round(r.y + r.height));
      }
    } catch (err) {}
    return DESKTOP_TITLEBAR_FALLBACK;
  }
  function widgetTopMin() {
    try {
      return Math.max(0, desktopTitlebarBottom());
    } catch (err) {
      return 0;
    }
  }
  function clampWidgetTop(v, maxT) {
    var min = widgetTopMin();
    var t = Number(v);
    if (!isFinite(t)) t = min;
    var hi = 1 / 0;
    if (maxT !== void 0 && isFinite(Number(maxT))) hi = Math.max(min, Number(maxT));
    return Math.max(min, Math.min(t, hi));
  }
  var body = document.createElement('div');
  body.className = 'dshwv-body';
  body.appendChild(img);
  body.appendChild(bubbleBox);
  root.appendChild(body);
  const menuControls = document.createElement('div');
  menuControls.className = 'dshwv-menu-controls';
  menuControls.append(menuBtn, timelineSettings);
  root.appendChild(menuControls);
  dshwBodyAppend(root);
  dshwBodyAppend(menuBox);
  var dshwCenterX = 44.25;
  var dshwCenterY = 36;
  function measureBubbleCenter() {
    try {
      var svg = bubbleBox && bubbleBox.querySelector('svg');
      var shape = svg && svg.querySelector('.dshwv-bshape');
      if (!shape || typeof shape.getBBox !== 'function') return;
      var bb = shape.getBBox();
      if (!bb || !isFinite(bb.x + bb.y + bb.width + bb.height) || bb.width <= 0 || bb.height <= 0) return;
      var cx = ((bb.x + bb.width / 2) / 1026) * 100;
      var cy = ((bb.y + bb.height / 2) / 700) * 100;
      if (!isFinite(cx) || !isFinite(cy)) return;
      dshwCenterX = cx;
      dshwCenterY = cy;
      try {
        var s = root.style;
        s.setProperty('--dshw-vx', cx + '%');
        s.setProperty('--dshw-vy', cy + '%');
      } catch (err) {}
    } catch (err) {}
  }
  measureBubbleCenter();
  try {
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(measureBubbleCenter);
  } catch (err) {}
  setTimeout(measureBubbleCenter, 120);
  try {
    lifetime.listen(window, 'load', function () {
      measureBubbleCenter();
    });
  } catch (err) {}
  var state = {
    scale: 1.5,
    h: 'right',
    hOff: 0,
    v: 'bottom',
    vOff: 0,
    left: 0,
    top: 0,
    flip: false
  };
  var SNAP_KEY = 'timeline.whale.snap';
  var SNAP_VER = 3;
  const desktopSnapDistance = 36;
  const SNAP_DEFAULTS = {
    mode: desktopSnap ? 'px' : 'ratio',
    ratio: {
      L: 10,
      T: 0,
      R: 10,
      B: 15,
      F: 50
    },
    px: desktopSnap
      ? {L: desktopSnapDistance, T: desktopSnapDistance, R: desktopSnapDistance, B: desktopSnapDistance, F: -1}
      : {L: 80, T: 0, R: 80, B: 80, F: -1}
  };
  var snapConfig = null;
  function cloneSnap(c) {
    return {
      mode: c.mode,
      ratio: {
        L: c.ratio.L,
        T: c.ratio.T,
        R: c.ratio.R,
        B: c.ratio.B,
        F: c.ratio.F
      },
      px: {
        L: c.px.L,
        T: c.px.T,
        R: c.px.R,
        B: c.px.B,
        F: c.px.F
      }
    };
  }
  function clampSnapKey(mode, key, val, vp) {
    try {
      if (mode === 'px') {
        var w = Math.max(1, vp.w),
          h = Math.max(1, vp.h);
        var p = snapEdit ? snapEdit.px : snapConfig.px;
        if (key === 'L') return Math.max(0, Math.min(val, p.F >= 0 ? p.F : w / 2));
        if (key === 'R') return Math.max(0, Math.min(val, Math.max(0, w - (p.F >= 0 ? p.F : w / 2))));
        if (key === 'T') return Math.max(0, Math.min(val, Math.max(0, h - p.B)));
        if (key === 'B') return Math.max(0, Math.min(val, Math.max(0, h - p.T)));
        if (key === 'F') return Math.max(p.L, Math.min(val, Math.max(p.L, w - p.R)));
      } else {
        var r = snapEdit ? snapEdit.ratio : snapConfig.ratio;
        if (key === 'L') return Math.max(0, Math.min(val, r.F));
        if (key === 'R') return Math.max(0, Math.min(val, 100 - r.F));
        if (key === 'T') return Math.max(0, Math.min(val, 100 - r.B));
        if (key === 'B') return Math.max(0, Math.min(val, 100 - r.T));
        if (key === 'F') return Math.max(r.L, Math.min(val, 100 - r.R));
      }
    } catch (err) {}
    return val;
  }
  function fixSnapConfig(cfg, mode) {
    try {
      var m = mode || cfg.mode;
      if (m === 'off') return;
      var vp = viewport();
      if (m === 'px') {
        var w = Math.max(1, vp.w),
          h = Math.max(1, vp.h);
        if (!(cfg.px.F >= 0)) {
          cfg.px.F = Math.round(w / 2);
          if (!(cfg.px.L > 0)) cfg.px.L = SNAP_DEFAULTS.px.L;
          if (!(cfg.px.R > 0)) cfg.px.R = SNAP_DEFAULTS.px.R;
          cfg.px.B = Math.max(0, cfg.px.B > 0 ? cfg.px.B : SNAP_DEFAULTS.px.B);
          cfg.px.T = Math.max(0, Math.min(cfg.px.T, Math.max(0, h - cfg.px.B)));
        }
        cfg.px.L = Math.max(0, Math.min(cfg.px.L, cfg.px.F));
        cfg.px.R = Math.max(0, Math.min(cfg.px.R, Math.max(0, w - cfg.px.F)));
        cfg.px.F = Math.max(cfg.px.L, Math.min(cfg.px.F, Math.max(cfg.px.L, w - cfg.px.R)));
        cfg.px.L = Math.max(0, Math.min(cfg.px.L, cfg.px.F));
        cfg.px.R = Math.max(0, Math.min(cfg.px.R, Math.max(0, w - cfg.px.F)));
        cfg.px.T = Math.max(0, Math.min(cfg.px.T, Math.max(0, h - cfg.px.B)));
        cfg.px.B = Math.max(0, Math.min(cfg.px.B, Math.max(0, h - cfg.px.T)));
        cfg.px.T = Math.max(0, Math.min(cfg.px.T, Math.max(0, h - cfg.px.B)));
      } else {
        cfg.ratio.L = Math.max(0, Math.min(cfg.ratio.L, cfg.ratio.F));
        cfg.ratio.R = Math.max(0, Math.min(cfg.ratio.R, 100 - cfg.ratio.F));
        cfg.ratio.F = Math.max(cfg.ratio.L, Math.min(cfg.ratio.F, 100 - cfg.ratio.R));
        cfg.ratio.L = Math.max(0, Math.min(cfg.ratio.L, cfg.ratio.F));
        cfg.ratio.R = Math.max(0, Math.min(cfg.ratio.R, 100 - cfg.ratio.F));
        cfg.ratio.T = Math.max(0, Math.min(cfg.ratio.T, 100 - cfg.ratio.B));
        cfg.ratio.B = Math.max(0, Math.min(cfg.ratio.B, 100 - cfg.ratio.T));
        cfg.ratio.T = Math.max(0, Math.min(cfg.ratio.T, 100 - cfg.ratio.B));
      }
    } catch (err) {}
  }
  function loadSnapConfig() {
    snapConfig = cloneSnap(SNAP_DEFAULTS);
    try {
      var raw = localStorage.getItem(SNAP_KEY);
      if (raw) {
        var d = JSON.parse(raw);
        if (d && d.v === SNAP_VER) {
          if (d.mode === 'ratio' || d.mode === 'px' || d.mode === 'off') snapConfig.mode = d.mode;
          var keys = ['L', 'T', 'R', 'B', 'F'];
          var i, k;
          if (d.ratio)
            for (i = 0; i < keys.length; i++) {
              k = keys[i];
              if (typeof d.ratio[k] === 'number' && isFinite(d.ratio[k])) snapConfig.ratio[k] = d.ratio[k];
            }
          if (d.px)
            for (i = 0; i < keys.length; i++) {
              k = keys[i];
              if (typeof d.px[k] === 'number' && isFinite(d.px[k])) snapConfig.px[k] = d.px[k];
            }
        }
      }
    } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
    fixSnapConfig(snapConfig, 'ratio');
    fixSnapConfig(snapConfig, 'px');
  }
  function saveSnapConfig() {
    try {
      var out = cloneSnap(snapConfig);
      out.v = SNAP_VER;
      localStorage.setItem(SNAP_KEY, JSON.stringify(out));
    } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
  }
  loadSnapConfig();
  var settleTimer = null;
  var animDelayTimer = null;
  var drag = null;
  var pointerListeners = null, touchListeners = null;
  var animId = null;
  var bubbleShown = false;
  var bubbleTimer = null;
  var BUBBLE_STYLE_CLASS = {
    A: 'dshwv-label',
    B: 'dshwv-amount',
    P: 'dshwv-period',
    C: 'dshwv-hint'
  };
  function pickOne(arr) {
    return arr[Math.floor(Math.random() * arr.length)];
  }
  function singleCenter(style, text, color, wrap) {
    return [
      null,
      {
        t: text,
        s: style,
        c: color || '',
        w: !!wrap
      },
      null
    ];
  }
  function pickRandomLines() {
    const lines = bubbleDefaultRandomLines();
    return singleCenter('A', lines[bubblePickLine(lines)].t);
  }
  function applyBubbleLines(lines) {
    if (lines && lines.gif)
      if (gifFailed)
        lines = singleCenter(
          'A',
          pickOne(['gif 加载失败了...', '今天没有动图给你看~', '呜呜 动图不见了...']),
          '',
          true
        );
      else {
        if (gifFadeTimer) {
          clearTimeout(gifFadeTimer);
          gifFadeTimer = null;
        }
        gifEl.style.display = 'block';
        gifEl.style.opacity = '';
        labelEl.style.display = 'none';
        amountEl.style.display = 'none';
        hintEl.style.display = 'none';
        return;
      }
    if (gifFadeTimer) {
      clearTimeout(gifFadeTimer);
      gifFadeTimer = null;
    }
    gifEl.style.display = 'none';
    gifEl.style.opacity = '';
    var els = [labelEl, amountEl, hintEl];
    for (var i = 0; i < 3; i++) {
      var el = els[i];
      var ln = lines && lines[i];
      if (ln) {
        el.style.display = '';
        el.className = (BUBBLE_STYLE_CLASS[ln.s] || 'dshwv-label') + (ln.w ? ' dshwv-wrap' : '');
        el.textContent = ln.t;
        el.style.color = ln.c || '';
      } else {
        el.style.display = 'none';
        el.textContent = '';
        el.style.color = '';
      }
    }
  }
  var bubbleSwapTimer = null;
  var hintFadeTimer = null;
  var gifFadeTimer = null;
  function restoreBubbleLines() {
    if (bubbleSwapTimer) {
      clearTimeout(bubbleSwapTimer);
      bubbleSwapTimer = null;
    }
    if (hintFadeTimer) {
      clearTimeout(hintFadeTimer);
      hintFadeTimer = null;
    }
    if (gifFadeTimer) {
      clearTimeout(gifFadeTimer);
      gifFadeTimer = null;
    }
    textBox.style.transition = '';
    textBox.style.opacity = '';
    gifEl.style.display = 'none';
    gifEl.style.opacity = '';
    labelEl.style.display = '';
    labelEl.className = 'dshwv-label';
    labelEl.textContent = '游戏时钟';
    labelEl.style.color = '';
    labelEl.style.opacity = '';
    amountEl.style.display = '';
    amountEl.className = 'dshwv-amount';
    amountEl.style.color = '';
    amountEl.style.opacity = '';
    hintEl.style.display = '';
    hintEl.className = 'dshwv-hint';
    hintEl.style.color = '';
    hintEl.style.opacity = '';
    render();
  }
  var costBubbleTimer = null;
  var bubbleTtlTimer = null;
  var bubbleTtlDeadline = 0;
  function bubbleTtlArmed(ttlMs) {
    try {
      if (ttlMs > 0) bubbleTtlDeadline = Date.now() + ttlMs;
      else bubbleTtlDeadline = 0;
    } catch (err) {
      bubbleTtlDeadline = 0;
    }
  }
  function bubbleTtlClear() {
    bubbleTtlDeadline = 0;
  }
  function bubbleTtlSweep() {
    try {
      if (bubbleTtlTimer || !bubbleTtlDeadline) return;
      if (!bubbleScene || !(bubbleScene.ttlMs > 0)) {
        bubbleTtlDeadline = 0;
        return;
      }
      if (Date.now() < bubbleTtlDeadline) return;
      bubbleTtlDeadline = 0;
      bubbleAutoClose();
    } catch (err) {}
  }
  try {
    lifetime.listen(document, 'visibilitychange', function () {
      try {
        if (!document.hidden) bubbleTtlSweep();
      } catch (err) {}
    });
    lifetime.listen(window, 'focus', function () {
      bubbleTtlSweep();
    });
    lifetime.listen(window, 'pageshow', function () {
      bubbleTtlSweep();
    });
    setInterval(bubbleTtlSweep, 1e3);
  } catch (err) {}
  var bubbleScene = null;
  var bubbleSeq = bubbleDefaultQueue();
  var bubbleSeqIdx = 0;
  var bubbleRoundOn = false;
  var bubbleCfg = null;
  var bubbleLib = [];
  var bubbleTapAdvance = false;
  function framePaintDefaults() {
    return {
      bgOn: true,
      bg: '#FFF8ED',
      bgAlpha: 1,
      lineOn: true,
      line: '#503735',
      lineW: 18,
      lineAlpha: 1,
      dashOn: false,
      dash: '0',
      cap: 'round',
      join: 'round'
    };
  }
  function frameSlotDefaults(kind) {
    var base = {
      dx: 0,
      dy: 0,
      scale: 1,
      kind: 'svg',
      svgPreset: 'classic',
      svgCode: '',
      imgId: '',
      imgScale: 1,
      imgOpacity: 1,
      paint: framePaintDefaults()
    };
    if (kind === 'small1' || kind === 'small2') base.on = true;
    return base;
  }
  function frameBuiltin() {
    return {
      id: BUILTIN_FRAME_ID,
      name: '经典（内置）',
      builtin: true,
      pinned: 0,
      createdAt: 0,
      textColor: '',
      safe: {
        x: 190,
        y: 90,
        w: 646,
        h: 400
      },
      slots: {
        big: frameSlotDefaults('big'),
        small1: frameSlotDefaults('small1'),
        small2: frameSlotDefaults('small2')
      }
    };
  }
  function frameNum(v, def, min, max) {
    var n = Number(v);
    if (!isFinite(n)) n = def;
    if (typeof min === 'number' && n < min) n = min;
    if (typeof max === 'number' && n > max) n = max;
    return Math.round(n * 1e3) / 1e3;
  }
  function frameColor(v, def) {
    var s = String(v == null ? '' : v).trim();
    if (/^#[0-9a-fA-F]{3}$/.test(s) || /^#[0-9a-fA-F]{6}$/.test(s)) return s;
    if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(,\s*(0|1|0?\.\d+)\s*)?\)$/.test(s)) return s;
    if (s === 'transparent' || s === 'none') return s;
    return def;
  }
  function frameNormPaint(raw) {
    var d = framePaintDefaults();
    var p = raw && typeof raw === 'object' ? raw : {};
    var out = {};
    out.bgOn = p.bgOn === void 0 ? d.bgOn : p.bgOn !== false;
    out.bg = frameColor(p.bg, d.bg);
    out.bgAlpha = frameNum(p.bgAlpha, d.bgAlpha, 0, 1);
    out.lineOn = p.lineOn === void 0 ? d.lineOn : p.lineOn !== false;
    out.line = frameColor(p.line, d.line);
    out.lineW = frameNum(p.lineW, d.lineW, 0, 120);
    out.lineAlpha = frameNum(p.lineAlpha, d.lineAlpha, 0, 1);
    out.dashOn = p.dashOn === true;
    out.dash = /^[0-9][0-9.,\s]*$/.test(String(p.dash == null ? '' : p.dash).trim())
      ? String(p.dash).trim().slice(0, 40)
      : d.dash;
    out.cap = p.cap === 'butt' || p.cap === 'square' || p.cap === 'round' ? p.cap : d.cap;
    out.join = p.join === 'miter' || p.join === 'bevel' || p.join === 'round' ? p.join : d.join;
    return out;
  }
  function frameNormSlot(raw, kind) {
    var d = frameSlotDefaults(kind);
    var s = raw && typeof raw === 'object' ? raw : {};
    var out = {
      dx: frameNum(s.dx, d.dx, -FRAME_W, FRAME_W),
      dy: frameNum(s.dy, d.dy, -FRAME_H, FRAME_H),
      scale: frameNum(s.scale, d.scale, 0.2, 4),
      kind: s.kind === 'image' ? 'image' : 'svg',
      svgPreset: FRAME_PRESETS.indexOf(s.svgPreset) >= 0 ? s.svgPreset : d.svgPreset,
      svgCode: String(s.svgCode == null ? '' : s.svgCode).slice(0, 8e3),
      imgId: String(s.imgId == null ? '' : s.imgId).slice(0, 64),
      imgScale: frameNum(s.imgScale, d.imgScale, 0.1, 6),
      imgOpacity: frameNum(s.imgOpacity, d.imgOpacity, 0, 1),
      paint: frameNormPaint(s.paint)
    };
    if (kind === 'small1' || kind === 'small2') out.on = s.on === void 0 ? true : s.on !== false;
    return out;
  }
  function frameNormSafe(raw) {
    var d = frameBuiltin().safe;
    var s = raw && typeof raw === 'object' ? raw : {};
    var w = frameNum(s.w, d.w, 40, FRAME_W);
    var h = frameNum(s.h, d.h, 40, FRAME_H);
    var x = frameNum(s.x, d.x, 0, FRAME_W - w);
    var y = frameNum(s.y, d.y, 0, FRAME_H - h);
    return {
      x: x,
      y: y,
      w: w,
      h: h
    };
  }
  function frameNormOne(raw, idx) {
    var s = raw && typeof raw === 'object' ? raw : {};
    var id = String(s.id == null ? '' : s.id)
      .trim()
      .slice(0, 64);
    if (!id) id = 'frame_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
    var slotsIn = s.slots && typeof s.slots === 'object' ? s.slots : {};
    return {
      id: id,
      name:
        String(s.name == null ? '' : s.name)
          .trim()
          .slice(0, 24) || '泡泡框' + (idx + 1),
      builtin: s.builtin === true,
      pinned: Math.round(frameNum(s.pinned, 0, 0, 9999)),
      createdAt: Math.round(frameNum(s.createdAt, Date.now(), 0, 1e15)),
      textColor: frameColor(s.textColor, ''),
      safe: frameNormSafe(s.safe),
      slots: {
        big: frameNormSlot(slotsIn.big, 'big'),
        small1: frameNormSlot(slotsIn.small1, 'small1'),
        small2: frameNormSlot(slotsIn.small2, 'small2')
      }
    };
  }
  function framesNorm(list, defId) {
    var out = [];
    var arr = Array.isArray(list) ? list : [];
    for (var i = 0; i < arr.length && out.length < 50; i++) {
      var f = frameNormOne(arr[i], i);
      if (f.id === BUILTIN_FRAME_ID) continue;
      out.push(f);
    }
    var def = String(defId == null ? '' : defId);
    if (
      !out.some(function (x) {
        return x.id === def;
      }) &&
      def !== BUILTIN_FRAME_ID
    )
      def = BUILTIN_FRAME_ID;
    out.sort(function (a, b) {
      return b.pinned - a.pinned || b.createdAt - a.createdAt;
    });
    return {
      frames: out.concat([frameBuiltin()]),
      defaultFrameId: def
    };
  }
  var bubbleFrames = null;
  function syncFramesFromCfg() {
    try {
      var cfg = bubbleCfg && typeof bubbleCfg === 'object' ? bubbleCfg : {};
      bubbleFrames = framesNorm(cfg.frames, cfg.defaultFrameId);
    } catch (err) {
      bubbleFrames = framesNorm(null, null);
    }
    return bubbleFrames;
  }
  function framesNow() {
    if (!bubbleFrames) syncFramesFromCfg();
    return bubbleFrames;
  }
  function framesAreCustom() {
    var f = framesNow();
    var custom = f.frames.some(function (x) {
      return x.id !== BUILTIN_FRAME_ID;
    });
    return custom || f.defaultFrameId !== BUILTIN_FRAME_ID;
  }
  function framesShouldPersist() {
    try {
      if (framesAreCustom()) return true;
      return !!(bubbleCfg && Array.isArray(bubbleCfg.frames));
    } catch (err) {
      return false;
    }
  }
  function frameById(id) {
    var f = framesNow();
    var want = String(id == null ? '' : id);
    for (var i = 0; i < f.frames.length; i++) if (f.frames[i].id === want) return f.frames[i];
    return null;
  }
  function resolveFrameForStep(step) {
    try {
      var f = framesNow();
      var byStep = step && step.frameId ? frameById(step.frameId) : null;
      if (byStep) return byStep;
      var byDef = f.defaultFrameId ? frameById(f.defaultFrameId) : null;
      if (byDef) return byDef;
    } catch (err) {}
    return frameBuiltin();
  }
  function mergeSlotPaint(frame, override, slot) {
    var base = framePaintDefaults();
    try {
      if (frame && frame.slots && frame.slots[slot] && frame.slots[slot].paint) base = frame.slots[slot].paint;
    } catch (err) {}
    var ov =
      override && typeof override === 'object' && override[slot] && typeof override[slot] === 'object'
        ? override[slot]
        : null;
    if (!ov) return base;
    var known = frameNormPaint(ov);
    var out = {};
    for (var k in base) if (Object.prototype.hasOwnProperty.call(base, k)) out[k] = base[k];
    for (var k2 in known) {
      if (!Object.prototype.hasOwnProperty.call(known, k2)) continue;
      if (!Object.prototype.hasOwnProperty.call(ov, k2)) continue;
      out[k2] = known[k2];
    }
    return out;
  }
  function frameNumStr(n) {
    var v = Math.round(Number(n) * 100) / 100;
    return String(isFinite(v) ? v : 0);
  }
  function frameShapeAttrs(paint, mode) {
    var a = '';
    a += ' fill="' + (paint.bgOn ? paint.bg : 'none') + '"';
    a += ' stroke="' + (paint.lineOn ? paint.line : 'none') + '"';
    if (paint.lineOn && paint.lineW > 0) a += ' stroke-width="' + frameNumStr(paint.lineW) + '"';
    if (mode === 'path') {
      if (paint.join) a += ' stroke-linejoin="' + paint.join + '"';
      if (paint.cap) a += ' stroke-linecap="' + paint.cap + '"';
    }
    if (paint.dashOn && paint.dash && paint.dash !== '0') a += ' stroke-dasharray="' + paint.dash + '"';
    if (paint.bgOn && paint.bgAlpha < 1) a += ' fill-opacity="' + frameNumStr(paint.bgAlpha) + '"';
    if (paint.lineOn && paint.lineAlpha < 1) a += ' stroke-opacity="' + frameNumStr(paint.lineAlpha) + '"';
    return a;
  }
  function frameHitShapeMarkup(slot, paint, code, preset, base, cls, dx, dy, sc) {
    try {
      var HITA = ' fill="#FFF8ED" fill-opacity="0.004" stroke="none"';
      var kind = cls || 'dshwv-bshape';
      if (slot && slot.kind === 'image' && slot.imgId)
        try {
          var gbox = base
            ? {
                x: base.cx - base.rx,
                y: base.cy - base.ry,
                w: base.rx * 2,
                h: base.ry * 2
              }
            : FRAME_BOX;
          var attrs = frameImageGeom(gbox, dx || 0, dy || 0, sc || 1, slot);
          var mx = / x="([^"]+)"/.exec(attrs);
          var my = / y="([^"]+)"/.exec(attrs);
          var mw = / width="([^"]+)"/.exec(attrs);
          var mh = / height="([^"]+)"/.exec(attrs);
          if (mx && my && mw && mh) {
            var rx0 = Number(mx[1]),
              ry0 = Number(my[1]),
              rw0 = Number(mw[1]),
              rh0 = Number(mh[1]);
            var id0 = String(slot.imgId);
            var ob =
              typeof frameEditOpaqueCache !== 'undefined' && frameEditOpaqueCache ? frameEditOpaqueCache[id0] : null;
            if (ob && isFinite(ob.ar) && ob.ar > 0 && rw0 > 0 && rh0 > 0) {
              var dw = rw0;
              var dh = rh0;
              if (ob.ar > rw0 / rh0) dh = rw0 / ob.ar;
              else dw = rh0 * ob.ar;
              var ox0 = rx0 + (rw0 - dw) / 2;
              var oy0 = ry0 + (rh0 - dh) / 2;
              var hx = ox0 + dw * ob.fx;
              var hy = oy0 + dh * ob.fy;
              var hw = dw * ob.fw;
              var hh = dh * ob.fh;
              if (hw >= 8 && hh >= 8)
                return (
                  '<rect class="' +
                  kind +
                  '"' +
                  HITA +
                  ' x="' +
                  frameNumStr(hx) +
                  '" y="' +
                  frameNumStr(hy) +
                  '" width="' +
                  frameNumStr(hw) +
                  '" height="' +
                  frameNumStr(hh) +
                  '"/>'
                );
            } else
              try {
                if (typeof frameEditOpaqueEnsure === 'function')
                  frameEditOpaqueEnsure(id0, function () {
                    try {
                      if (typeof frameReapplyCurrent === 'function') frameReapplyCurrent();
                    } catch (err) {}
                  });
              } catch (err) {}
            return (
              '<rect class="' +
              kind +
              '"' +
              HITA +
              ' x="' +
              mx[1] +
              '" y="' +
              my[1] +
              '" width="' +
              mw[1] +
              '" height="' +
              mh[1] +
              '"/>'
            );
          }
        } catch (err) {}
      if (!base) {
        if (code) return '<g class="' + kind + '"' + HITA + '>' + code + '</g>';
        var d = preset === 'roundrect' || preset === 'zigzag' ? framePresetBoxD(preset) : FRAME_CLASSIC_BIG_D;
        if (!d) d = FRAME_CLASSIC_BIG_D;
        return '<path class="' + kind + '"' + HITA + ' d="' + d + '"/>';
      }
      if (code) {
        var trc =
          'translate(' +
          frameNumStr(base.cx + (dx || 0)) +
          ' ' +
          frameNumStr(base.cy + (dy || 0)) +
          ') scale(' +
          frameNumStr(sc || 1) +
          ') translate(' +
          frameNumStr(-base.cx) +
          ' ' +
          frameNumStr(-base.cy) +
          ')';
        return '<g class="' + kind + '"' + HITA + ' transform="' + trc + '">' + code + '</g>';
      }
      if (preset === 'roundrect' || preset === 'zigzag') {
        var d2 = framePresetBoxD(preset);
        if (d2) {
          var bcx = FRAME_BOX.x + FRAME_BOX.w / 2;
          var bcy = FRAME_BOX.y + FRAME_BOX.h / 2;
          var kx = (base.rx * (sc || 1)) / (FRAME_BOX.w / 2);
          var ky = (base.ry * (sc || 1)) / (FRAME_BOX.h / 2);
          var trp =
            'translate(' +
            frameNumStr(base.cx + (dx || 0)) +
            ' ' +
            frameNumStr(base.cy + (dy || 0)) +
            ') scale(' +
            frameNumStr(kx) +
            ' ' +
            frameNumStr(ky) +
            ') translate(' +
            frameNumStr(-bcx) +
            ' ' +
            frameNumStr(-bcy) +
            ')';
          return '<path class="' + kind + '"' + HITA + ' transform="' + trp + '" d="' + d2 + '"/>';
        }
      }
      return (
        '<ellipse class="' +
        kind +
        '" cx="' +
        frameNumStr(base.cx + (dx || 0)) +
        '" cy="' +
        frameNumStr(base.cy + (dy || 0)) +
        '" rx="' +
        frameNumStr(base.rx * (sc || 1)) +
        '" ry="' +
        frameNumStr(base.ry * (sc || 1)) +
        '"' +
        HITA +
        '/>'
      );
    } catch (err) {
      return '';
    }
  }
  function frameImageGeom(box, dx, dy, sc, slot) {
    try {
      var b = box || FRAME_BOX;
      var s = isFinite(sc) && sc > 0 ? Number(sc) : 1;
      var ox = Number(dx) || 0;
      var oy = Number(dy) || 0;
      var op = slot && isFinite(slot.imgOpacity) ? Number(slot.imgOpacity) : 1;
      if (!(op >= 0)) op = 1;
      if (op > 1) op = 1;
      var sc2 = slot && isFinite(slot.imgScale) && Number(slot.imgScale) > 0 ? Number(slot.imgScale) : 1;
      var w = b.w * s * sc2;
      var h = b.h * s * sc2;
      var x = b.x * s + (b.x + b.w / 2) * (1 - s) + ox + (b.w * s * (1 - sc2)) / 2;
      var y = b.y * s + (b.y + b.h / 2) * (1 - s) + oy + (b.h * s * (1 - sc2)) / 2;
      var url = '/api/pet/bubble-img.png?id=' + encodeURIComponent(String(slot && slot.imgId ? slot.imgId : ''));
      return (
        ' href="' +
        url +
        '" x="' +
        frameNumStr(x) +
        '" y="' +
        frameNumStr(y) +
        '" width="' +
        frameNumStr(w) +
        '" height="' +
        frameNumStr(h) +
        '" preserveAspectRatio="xMidYMid meet"' +
        (op < 1 ? ' opacity="' + frameNumStr(op) + '"' : '')
      );
    } catch (err) {
      return '';
    }
  }
  function frameSvgMarkup(frame, override, opts) {
    try {
      if (!FRAME_CLASSIC_BIG_D || !FRAME_CLASSIC_SMALL || !FRAME_CLASSIC_SMALL.length) return FRAME_CLASSIC_MARKUP;
      var f = frame || frameBuiltin();
      var slots = f.slots || {};
      var bigP = mergeSlotPaint(f, override, 'big');
      var s1P = mergeSlotPaint(f, override, 'small1');
      var s2P = mergeSlotPaint(f, override, 'small2');
      var big = slots.big || frameSlotDefaults('big');
      var s1 = slots.small1 || frameSlotDefaults('small1');
      var s2 = slots.small2 || frameSlotDefaults('small2');
      var body = '';
      var bigPreset = String(big.svgPreset || 'classic');
      var bigCode = frameSvgClean(big.svgCode);
      var bigInner = '';
      if (big.kind === 'image' && big.imgId)
        bigInner =
          '<image class="dshwv-bshape"' +
          frameImageGeom(FRAME_BOX, 0, 0, 1, big) +
          '/>' +
          frameHitShapeMarkup(big, bigP, bigCode, bigPreset);
      else if (bigCode) bigInner = '<g class="dshwv-bshape"' + frameShapeAttrs(bigP, 'path') + '>' + bigCode + '</g>';
      else if (bigPreset === 'roundrect' || bigPreset === 'zigzag') {
        var presetD = framePresetBoxD(bigPreset);
        if (presetD) bigInner = '<path class="dshwv-bshape"' + frameShapeAttrs(bigP, 'path') + ' d="' + presetD + '"/>';
        else {
          framePresetWarnOnce(bigPreset);
          bigInner =
            '<path class="dshwv-bshape"' + frameShapeAttrs(bigP, 'path') + ' d="' + FRAME_CLASSIC_BIG_D + '"/>';
        }
      } else {
        if (bigPreset !== 'classic') framePresetWarnOnce(bigPreset);
        bigInner = '<path class="dshwv-bshape"' + frameShapeAttrs(bigP, 'path') + ' d="' + FRAME_CLASSIC_BIG_D + '"/>';
      }
      var bigTr = frameBigTransform(big);
      body += bigTr ? '<g transform="' + bigTr + '">' + bigInner + '</g>' : bigInner;
      function smallMarkup(base, slot, paint, cls) {
        if (!base) return '';
        if (!slot || slot.on === false) return '';
        var sc = isFinite(slot.scale) ? slot.scale : 1;
        var dx = Number(slot.dx) || 0;
        var dy = Number(slot.dy) || 0;
        var code = frameSvgClean(slot.svgCode);
        if (slot.kind === 'image' && slot.imgId) {
          var bx = {
            x: base.cx - base.rx,
            y: base.cy - base.ry,
            w: base.rx * 2,
            h: base.ry * 2
          };
          return (
            '<image class="' +
            cls +
            '"' +
            frameImageGeom(bx, dx, dy, sc, slot) +
            '/>' +
            frameHitShapeMarkup(
              slot,
              paint,
              code,
              String(slot.svgPreset || 'classic'),
              base,
              cls,
              dx,
              dy,
              sc
            )
          );
        }
        if (code) {
          var trc =
            'translate(' +
            frameNumStr(base.cx + dx) +
            ' ' +
            frameNumStr(base.cy + dy) +
            ') scale(' +
            frameNumStr(sc) +
            ') translate(' +
            frameNumStr(-base.cx) +
            ' ' +
            frameNumStr(-base.cy) +
            ')';
          return (
            '<g class="' + cls + '"' + frameShapeAttrs(paint, 'path') + ' transform="' + trc + '">' + code + '</g>'
          );
        }
        var preset = String(slot.svgPreset || 'classic');
        if (preset === 'roundrect' || preset === 'zigzag') {
          var d2 = framePresetBoxD(preset);
          if (d2) {
            var bcx = FRAME_BOX.x + FRAME_BOX.w / 2;
            var bcy = FRAME_BOX.y + FRAME_BOX.h / 2;
            var kx = (base.rx * sc) / (FRAME_BOX.w / 2);
            var ky = (base.ry * sc) / (FRAME_BOX.h / 2);
            var trp =
              'translate(' +
              frameNumStr(base.cx + dx) +
              ' ' +
              frameNumStr(base.cy + dy) +
              ') scale(' +
              frameNumStr(kx) +
              ' ' +
              frameNumStr(ky) +
              ') translate(' +
              frameNumStr(-bcx) +
              ' ' +
              frameNumStr(-bcy) +
              ')';
            return (
              '<path class="' + cls + '"' + frameShapeAttrs(paint, 'path') + ' transform="' + trp + '" d="' + d2 + '"/>'
            );
          }
        }
        var cx = frameNumStr(base.cx + (slot.dx || 0));
        var cy = frameNumStr(base.cy + (slot.dy || 0));
        var rx = frameNumStr(base.rx * sc);
        var ry = frameNumStr(base.ry * sc);
        return (
          '<ellipse class="' +
          cls +
          '" cx="' +
          cx +
          '" cy="' +
          cy +
          '" rx="' +
          rx +
          '" ry="' +
          ry +
          '"' +
          frameShapeAttrs(paint, 'ellipse') +
          '/>'
        );
      }
      body += smallMarkup(FRAME_CLASSIC_SMALL[0], s1, s1P, 'dshwv-b1');
      body += smallMarkup(FRAME_CLASSIC_SMALL[1], s2, s2P, 'dshwv-b2');
      return (
        '<svg viewBox="0 0 1026 700" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">' +
        body +
        '</svg>'
      );
    } catch (err) {
      void reportDiagnostic('ui.asset_unavailable', err);
      return FRAME_CLASSIC_MARKUP;
    }
  }
  function frameThumbMarkup(frame, override) {
    try {
      return frameSvgMarkup(frame, override).replace('viewBox="0 0 1026 700"', 'viewBox="40 10 950 690"');
    } catch (err) {
      return FRAME_CLASSIC_MARKUP;
    }
  }
  function framePresetWarnOnce() {
    void reportDiagnostic('ui.asset_unavailable');
  }
  function applyBubbleFrame(frame, override) {
    try {
      if (!bubbleBox) return false;
      if (!bubbleShapeBox || !bubbleShapeBox.parentNode) {
        bubbleShapeBox = document.createElement('div');
        bubbleShapeBox.className = 'dshwv-shapewrap';
        bubbleBox.insertBefore(bubbleShapeBox, bubbleBox.firstChild || null);
      }
      bubbleShapeBox.innerHTML = frameSvgMarkup(frame, override);
      try {
        if (textBox) textBox.style.color = frame && frame.textColor ? String(frame.textColor) : '';
      } catch (err) {}
      applyBubbleTextFrame(frame);
      return true;
    } catch (err) {
      return false;
    }
  }
  var SAFE_LEGACY_W = 0.66;
  var SAFE_LEGACY_H = 0.64;
  function frameLegacySafe() {
    var w = SAFE_LEGACY_W * FRAME_W;
    var h = SAFE_LEGACY_H * FRAME_H;
    var cx = ((isFinite(dshwCenterX) ? Number(dshwCenterX) : 44.25) / 100) * FRAME_W;
    var cy = ((isFinite(dshwCenterY) ? Number(dshwCenterY) : 36) / 100) * FRAME_H;
    return frameNormSafe({
      x: cx - w / 2,
      y: cy - h / 2,
      w: w,
      h: h
    });
  }
  function frameTextStyleOf(frame) {
    try {
      if (!frame) return null;
      if (frame.builtin === true || frame.id === BUILTIN_FRAME_ID) return null;
      var s = frameNormSafe(frame.safe);
      if (!(s.w > 0) || !(s.h > 0)) return null;
      return {
        left: ((s.x + s.w / 2) / FRAME_W) * 100 + '%',
        top: ((s.y + s.h / 2) / FRAME_H) * 100 + '%',
        width: (s.w / FRAME_W) * 100 + '%',
        height: (s.h / FRAME_H) * 100 + '%'
      };
    } catch (err) {
      return null;
    }
  }
  function applyBubbleTextFrame(frame) {
    try {
      if (!textBox || !textBox.style) return;
      var st = frameTextStyleOf(frame);
      if (!st) {
        textBox.style.left = '';
        textBox.style.top = '';
        textBox.style.width = '';
        textBox.style.height = '';
        try {
          textBox.classList.remove('dshwv-textsafe');
        } catch (err) {}
        return;
      }
      textBox.style.left = st.left;
      textBox.style.top = st.top;
      textBox.style.width = st.width;
      textBox.style.height = st.height;
      try {
        textBox.classList.add('dshwv-textsafe');
      } catch (err) {}
    } catch (err) {}
  }
  var frameAppliedSig = null;
  function frameSigOf(frame, override) {
    try {
      return JSON.stringify([frame || null, override || null]);
    } catch (err) {
      return String(Date.now());
    }
  }
  function applyBubbleFrameFor(x) {
    try {
      var frame = resolveFrameForStep(x);
      var override = x && x.frameOverride && typeof x.frameOverride === 'object' ? x.frameOverride : null;
      var sig = frameSigOf(frame, override);
      if (sig === frameAppliedSig && bubbleBox && bubbleBox.querySelector('svg')) return true;
      if (applyBubbleFrame(frame, override)) {
        frameAppliedSig = sig;
        frameAppliedId = frame && frame.id ? String(frame.id) : '';
        frameAppliedOverride = override;
        return true;
      }
    } catch (err) {}
    return false;
  }
  function frameInvalidateApplied() {
    frameAppliedSig = null;
  }
  var frameAppliedId = '';
  var frameAppliedOverride = null;
  function frameReapplyCurrent() {
    try {
      if (!bubbleShown) return;
      applyBubbleFrameFor({
        frameId: frameAppliedId,
        frameOverride: frameAppliedOverride
      });
      if (bubbleLiveMods && textBox) bubbleRowsTo(textBox, bubbleLiveMods);
    } catch (err) {}
  }
  var frameEditMask = null;
  var frameEditCard = null;
  var frameEditTitleEl = null;
  var frameEditNameInp = null;
  var frameEditStageBox = null;
  var frameEditSafeRow = null;
  var frameEditShapeBox = null;
  var frameEditSlotsEl = null;
  var frameEditAttrsEl = null;
  var frameEditBtnsEl = null;
  var frameEditFields = null;
  var frameEditDraft = null;
  var frameEditSnap = '';
  var frameEditMode = 'new';
  var frameEditSel = 'big';
  var frameEditDrag = null;
  var frameEditU = 1;
  var frameEditOrig = null;
  function frameEsc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }
  function frameEditSlotsAll() {
    return ['big', 'small1', 'small2'];
  }
  function frameEditTargets() {
    return frameEditSel === 'all' ? frameEditSlotsAll() : [frameEditSel];
  }
  function frameEditHasBig() {
    return frameEditTargets().indexOf('big') >= 0;
  }
  function frameEditSlotOf(kind) {
    try {
      return frameEditDraft && frameEditDraft.slots ? frameEditDraft.slots[kind] : null;
    } catch (err) {
      return null;
    }
  }
  function frameEditMarkDirty() {
    try {
      if (frameEditNameInp) frameEditDraft.name = String(frameEditNameInp.value || '').slice(0, 24);
    } catch (err) {}
  }
  function frameEditIsDirty() {
    try {
      return JSON.stringify(frameEditDraft) !== frameEditSnap;
    } catch (err) {
      return true;
    }
  }
  function frameEditPreviewMods() {
    try {
      var step = bubbleEditItems && bubbleEditItems.length ? bubbleEditItems[0] : null;
      if (step)
        if (bubbleIsChoice(step)) {
          var o = bubbleChoiceOptions(step)[0];
          var it = o && o.item;
          if (it && Array.isArray(it.modules)) return JSON.parse(JSON.stringify(it.modules));
        } else if (Array.isArray(step.modules)) return JSON.parse(JSON.stringify(step.modules));
        else return bubbleDefaultModules(step.kind === 'random' ? 'random' : 'normal');
      var dq = bubbleDefaultQueue();
      if (dq && dq[0] && Array.isArray(dq[0].modules)) return JSON.parse(JSON.stringify(dq[0].modules));
    } catch (err) {}
    return [];
  }
  function frameEditSelectionDraw() {
    try {
      var svg = frameEditShapeBox ? frameEditShapeBox.querySelector('svg') : null;
      if (!svg) return;
      var old = svg.querySelectorAll('.dshwv-fesel');
      for (var k = 0; k < old.length; k++)
        try {
          old[k].parentNode.removeChild(old[k]);
        } catch (err) {}
      if (!frameEditSel || !frameEditDraft) return;
      var kinds = frameEditTargets();
      for (var i = 0; i < kinds.length; i++) {
        var kind = kinds[i];
        var sl = frameEditSlotOf(kind);
        if (!sl) continue;
        if (kind !== 'big' && sl.on === false) continue;
        var box = frameEditSlotContentBox(kind) || frameSlotBox(frameEditDraft, kind);
        var pad = 8;
        var r = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        r.setAttribute('class', 'dshwv-fesel');
        r.setAttribute('x', String(frameR2(box.x - pad)));
        r.setAttribute('y', String(frameR2(box.y - pad)));
        r.setAttribute('width', String(frameR2(Math.max(1, box.w + pad * 2))));
        r.setAttribute('height', String(frameR2(Math.max(1, box.h + pad * 2))));
        r.setAttribute('rx', '6');
        r.setAttribute('fill', 'none');
        r.setAttribute('stroke', '#a3444b');
        r.setAttribute('stroke-width', '3');
        r.setAttribute('stroke-dasharray', '10 8');
        r.setAttribute('pointer-events', 'none');
        svg.appendChild(r);
      }
    } catch (err) {}
  }
  function frameEditPreviewRefresh() {
    try {
      if (!frameEditStageBox || !frameEditDraft) return;
      var realW = 0;
      try {
        var rootEl = document.querySelector ? document.querySelector('.dshwv-root') : null;
        if (rootEl && rootEl.getBoundingClientRect) realW = Math.round(rootEl.getBoundingClientRect().width || 0);
      } catch (err) {}
      try {
        frameEditStageBox.style.width = '';
      } catch (err) {}
      var colW = Math.max(180, Math.round(frameEditStageBox.clientWidth || 380));
      var fitW = colW - 18;
      var W = realW > 60 ? realW : fitW;
      if (W > fitW) W = fitW;
      var H = Math.round((W * FRAME_H) / FRAME_W);
      frameEditU = W / FRAME_W;
      frameEditStageBox.innerHTML = '';
      var stage = document.createElement('div');
      stage.className = 'dshwv-festage';
      stage.style.width = W + 'px';
      stage.style.height = H + 'px';
      stage.style.setProperty('--dshw-u', frameEditU + 'px');
      try {
        stage.style.setProperty('--dshw-vx', dshwCenterX + '%');
        stage.style.setProperty('--dshw-vy', dshwCenterY + '%');
      } catch (err) {}
      var shape = document.createElement('div');
      shape.className = 'dshwv-feshapewrap';
      shape.style.position = 'absolute';
      shape.style.left = '0';
      shape.style.top = '0';
      shape.style.width = '100%';
      shape.style.height = '100%';
      shape.innerHTML = frameSvgMarkup(frameEditDraft, null);
      stage.appendChild(shape);
      var tb = document.createElement('div');
      tb.className = 'dshwv-text';
      tb.style.opacity = '1';
      tb.style.transition = 'none';
      tb.style.color = frameEditDraft.textColor ? String(frameEditDraft.textColor) : '';
      frameEditTextApply(tb);
      frameEditTextBox = tb;
      stage.appendChild(tb);
      stage.addEventListener('pointerdown', frameEditStageDown);
      frameEditStageBox.appendChild(stage);
      try {
        frameEditStageBox.style.margin = '0 auto';
        frameEditStageBox.style.width = Math.min(W + 18, colW) + 'px';
      } catch (err) {}
      frameEditShapeBox = shape;
      bubbleRowsTo(tb, frameEditPreviewMods());
      frameEditSelectionDraw();
      frameEditSafeDraw();
    } catch (err) {}
  }
  var frameEditSafeOn = true;
  var frameEditTextBox = null;
  var frameEditSafeDrag = null;
  function frameEditSafeDraw() {
    try {
      var svg = frameEditShapeBox ? frameEditShapeBox.querySelector('svg') : null;
      if (!svg || !frameEditDraft) return;
      var old = svg.querySelectorAll('.dshwv-fesafeg');
      for (var i = 0; i < old.length; i++)
        try {
          old[i].parentNode.removeChild(old[i]);
        } catch (err) {}
      if (!frameEditSafeOn) return;
      var s = frameNormSafe(frameEditDraft.safe);
      var g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      g.setAttribute('class', 'dshwv-fesafeg');
      var vis = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      vis.setAttribute('class', 'dshwv-fesaferect');
      vis.setAttribute('x', String(frameR2(s.x)));
      vis.setAttribute('y', String(frameR2(s.y)));
      vis.setAttribute('width', String(frameR2(s.w)));
      vis.setAttribute('height', String(frameR2(s.h)));
      vis.setAttribute('fill', 'rgba(163,68,75,.10)');
      vis.setAttribute('stroke', '#a3444b');
      vis.setAttribute('stroke-width', '3');
      vis.setAttribute('stroke-dasharray', '16 8');
      vis.setAttribute('pointer-events', 'auto');
      g.appendChild(vis);
      var hit = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      hit.setAttribute('class', 'dshwv-fesafehit');
      hit.setAttribute('x', String(frameR2(s.x)));
      hit.setAttribute('y', String(frameR2(s.y)));
      hit.setAttribute('width', String(frameR2(s.w)));
      hit.setAttribute('height', String(frameR2(s.h)));
      hit.setAttribute('fill', 'none');
      hit.setAttribute('stroke', 'transparent');
      hit.setAttribute('stroke-width', '26');
      hit.setAttribute('pointer-events', 'stroke');
      g.appendChild(hit);
      var HS = 18;
      var pts = [
        [s.x, s.y, 'nw'],
        [s.x + s.w / 2, s.y, 'n'],
        [s.x + s.w, s.y, 'ne'],
        [s.x + s.w, s.y + s.h / 2, 'e'],
        [s.x + s.w, s.y + s.h, 'se'],
        [s.x + s.w / 2, s.y + s.h, 's'],
        [s.x, s.y + s.h, 'sw'],
        [s.x, s.y + s.h / 2, 'w']
      ];
      for (var k = 0; k < pts.length; k++) {
        var h = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        h.setAttribute('class', 'dshwv-fesafeh');
        h.setAttribute('data-h', pts[k][2]);
        h.setAttribute('x', String(frameR2(pts[k][0] - HS / 2)));
        h.setAttribute('y', String(frameR2(pts[k][1] - HS / 2)));
        h.setAttribute('width', String(HS));
        h.setAttribute('height', String(HS));
        h.setAttribute('rx', '4');
        h.setAttribute('fill', '#ffffff');
        h.setAttribute('stroke', '#a3444b');
        h.setAttribute('stroke-width', '3');
        h.setAttribute('pointer-events', 'auto');
        g.appendChild(h);
      }
      svg.appendChild(g);
    } catch (err) {}
  }
  function frameSafeSnap(v, list) {
    for (var i = 0; i < list.length; i++) if (Math.abs(v - list[i]) <= 6) return list[i];
    return v;
  }
  function frameSafeSnapShift(x, w, list) {
    var a = frameSafeSnap(x, list);
    if (a !== x) return a;
    var b = frameSafeSnap(x + w, list);
    if (b !== x + w) return b - w;
    return x;
  }
  function frameSafeSnapTargets() {
    var xs = [0, FRAME_W / 2, FRAME_W];
    var ys = [0, FRAME_H / 2, FRAME_H];
    try {
      var kinds = ['big', 'small1', 'small2'];
      for (var i = 0; i < kinds.length; i++) {
        var sl = frameEditSlotOf(kinds[i]);
        if (!sl) continue;
        if (kinds[i] !== 'big' && sl.on === false) continue;
        var b = frameSlotBox(frameEditDraft, kinds[i]);
        var ox = Number(sl.dx) || 0;
        var oy = Number(sl.dy) || 0;
        xs.push(frameR2(b.x + ox), frameR2(b.x + ox + b.w), frameR2(b.x + ox + b.w / 2));
        ys.push(frameR2(b.y + oy), frameR2(b.y + oy + b.h), frameR2(b.y + oy + b.h / 2));
      }
    } catch (err) {}
    return {
      xs: xs,
      ys: ys
    };
  }
  function frameEditSetSafe(rect) {
    try {
      if (!frameEditDraft) return;
      frameEditDraft.safe = frameNormSafe(rect);
      frameEditMarkDirty();
      frameEditSafeDraw();
      frameEditSafeFieldsRefresh();
      frameEditTextRefresh();
    } catch (err) {}
  }
  function frameEditTextRefresh() {
    try {
      if (!frameEditTextBox || !frameEditDraft) return;
      frameEditTextBox.style.color = frameEditDraft.textColor ? String(frameEditDraft.textColor) : '';
      frameEditTextApply(frameEditTextBox);
    } catch (err) {}
  }
  function frameEditSafeHandleAt(target) {
    try {
      if (!frameEditSafeOn || !target || !target.closest) return '';
      var h = target.closest('.dshwv-fesafeh');
      if (h) return String(h.getAttribute('data-h') || '');
      if (target.closest('.dshwv-fesafehit')) return 'move';
      if (target.closest('.dshwv-fesaferect')) return 'move';
    } catch (err) {}
    return '';
  }
  function frameEditSafeDragBegin(mode, clientX, clientY) {
    try {
      if (!frameEditDraft) return;
      var s = frameNormSafe(frameEditDraft.safe);
      frameEditSafeDrag = {
        mode: mode,
        x0: clientX,
        y0: clientY,
        x: s.x,
        y: s.y,
        w: s.w,
        h: s.h,
        u: frameEditU > 0 ? frameEditU : 1
      };
      frameEditSafeDragMoveTo(clientX, clientY);
    } catch (err) {}
  }
  function frameEditSafeDragMoveTo(clientX, clientY) {
    try {
      if (!frameEditSafeDrag || !frameEditDraft) return;
      var d = frameEditSafeDrag;
      var dx = (clientX - d.x0) / d.u;
      var dy = (clientY - d.y0) / d.u;
      var st = frameSafeSnapTargets();
      var nx = d.x,
        ny = d.y,
        nw = d.w,
        nh = d.h;
      var m = d.mode;
      if (m === 'move') {
        nx = frameSafeSnapShift(Math.max(0, Math.min(FRAME_W - d.w, d.x + dx)), d.w, st.xs);
        ny = frameSafeSnapShift(Math.max(0, Math.min(FRAME_H - d.h, d.y + dy)), d.h, st.ys);
      } else {
        if (m.indexOf('w') >= 0) {
          var l = frameSafeSnap(d.x + dx, st.xs);
          l = Math.max(0, Math.min(d.x + d.w - 40, l));
          nw = d.x + d.w - l;
          nx = l;
        }
        if (m.indexOf('e') >= 0) {
          var r2 = frameSafeSnap(d.x + d.w + dx, st.xs);
          r2 = Math.max(d.x + 40, Math.min(FRAME_W, r2));
          nw = r2 - d.x;
        }
        if (m.indexOf('n') >= 0) {
          var t = frameSafeSnap(d.y + dy, st.ys);
          t = Math.max(0, Math.min(d.y + d.h - 40, t));
          nh = d.y + d.h - t;
          ny = t;
        }
        if (m.indexOf('s') >= 0) {
          var b2 = frameSafeSnap(d.y + d.h + dy, st.ys);
          b2 = Math.max(d.y + 40, Math.min(FRAME_H, b2));
          nh = b2 - d.y;
        }
      }
      frameEditSetSafe({
        x: nx,
        y: ny,
        w: nw,
        h: nh
      });
    } catch (err) {}
  }
  function frameEditSafeDragEnd() {
    frameEditSafeDrag = null;
  }
  function frameEditSafeKey(e, field) {
    try {
      var step = e.shiftKey ? 10 : e.altKey ? 0.2 : 1;
      var d =
        e.key === 'ArrowLeft'
          ? -step
          : e.key === 'ArrowRight'
            ? step
            : e.key === 'ArrowUp'
              ? -step
              : e.key === 'ArrowDown'
                ? step
                : 0;
      if (!d) return;
      try {
        e.preventDefault();
      } catch (err) {}
      var s = frameNormSafe(frameEditDraft.safe);
      if (field === 'x') s.x += d;
      else if (field === 'y') s.y += d;
      else if (field === 'w') s.w += d;
      else s.h += d;
      frameEditSetSafe(s);
    } catch (err) {}
  }
  function frameEditImageRectOf(kind) {
    try {
      var sl = frameEditSlotOf(kind);
      if (!sl || sl.kind !== 'image' || !sl.imgId) return null;
      var b = kind === 'big' ? FRAME_BOX : frameSlotBox(frameEditDraft, kind);
      if (!b) return null;
      var s = isFinite(sl.scale) && Number(sl.scale) > 0 ? Number(sl.scale) : 1;
      var sc2 = isFinite(sl.imgScale) && Number(sl.imgScale) > 0 ? Number(sl.imgScale) : 1;
      var dx = Number(sl.dx) || 0;
      var dy = Number(sl.dy) || 0;
      var w = b.w * s * sc2;
      var h = b.h * s * sc2;
      var x = b.x * s + (b.x + b.w / 2) * (1 - s) + dx + (b.w * s * (1 - sc2)) / 2;
      var y = b.y * s + (b.y + b.h / 2) * (1 - s) + dy + (b.h * s * (1 - sc2)) / 2;
      return {
        x: x,
        y: y,
        w: w,
        h: h
      };
    } catch (err) {
      return null;
    }
  }
  function frameEditSlotContentBox(kind) {
    try {
      var sl = frameEditSlotOf(kind);
      if (!sl) return null;
      if (sl.kind === 'image' && sl.imgId) {
        var r = frameEditImageRectOf(kind);
        if (!r) return null;
        var ob = frameEditOpaqueCache[String(sl.imgId)];
        if (!ob) {
          frameEditOpaqueEnsure(sl.imgId, function () {
            try {
              frameEditSelectionDraw();
            } catch (err) {}
          });
          return r;
        }
        var dw = r.w;
        var dh = r.h;
        if (ob.ar > r.w / r.h) dh = r.w / ob.ar;
        else dw = r.h * ob.ar;
        var ox = r.x + (r.w - dw) / 2;
        var oy = r.y + (r.h - dh) / 2;
        return {
          x: ox + dw * ob.fx,
          y: oy + dh * ob.fy,
          w: dw * ob.fw,
          h: dh * ob.fh
        };
      }
      var onCanvas = frameEditShapeBoxOnCanvas(kind);
      if (onCanvas && onCanvas.w > 0 && onCanvas.h > 0) return onCanvas;
      var box = frameSlotBox(frameEditDraft, kind);
      if (!box) return null;
      var s = isFinite(sl.scale) && Number(sl.scale) > 0 ? Number(sl.scale) : 1;
      var dx = Number(sl.dx) || 0;
      var dy = Number(sl.dy) || 0;
      var C = {
        x: box.x + box.w / 2,
        y: box.y + box.h / 2
      };
      var nw =
        kind === 'big'
          ? {
              w: FRAME_BOX.w,
              h: FRAME_BOX.h
            }
          : (function () {
              var base = FRAME_CLASSIC_SMALL[kind === 'small2' ? 1 : 0];
              return base
                ? {
                    w: base.rx * 2,
                    h: base.ry * 2
                  }
                : {
                    w: FRAME_BOX.w,
                    h: FRAME_BOX.h
                  };
            })();
      return {
        x: C.x - (nw.w * s) / 2 + dx,
        y: C.y - (nw.h * s) / 2 + dy,
        w: nw.w * s,
        h: nw.h * s
      };
    } catch (err) {
      return null;
    }
  }
  function frameEditScaleAboutContent(kind, newValue, which) {
    try {
      var sl = frameEditSlotOf(kind);
      if (!sl) return;
      var field = which === 'imgScale' ? 'imgScale' : 'scale';
      var lo = field === 'imgScale' ? 0.1 : 0.2;
      var hi = field === 'imgScale' ? 6 : 4;
      var v0 = isFinite(sl[field]) && Number(sl[field]) > 0 ? Number(sl[field]) : 1;
      var v1 = frameClampNum(newValue, lo, hi);
      if (Math.abs(v1 - v0) < 1e-6) return;
      var dx0 = Number(sl.dx) || 0;
      var dy0 = Number(sl.dy) || 0;
      sl.dx = 0;
      sl.dy = 0;
      sl[field] = v0;
      var b0 = frameEditSlotContentBox(kind);
      sl[field] = v1;
      var b1 = frameEditSlotContentBox(kind);
      sl[field] = v0;
      sl.dx = dx0;
      sl.dy = dy0;
      if (!b0 || !b1) return;
      var c0x = b0.x + b0.w / 2;
      var c0y = b0.y + b0.h / 2;
      var c1x = b1.x + b1.w / 2;
      var c1y = b1.y + b1.h / 2;
      sl.dx = frameR2(dx0 + (c0x - c1x));
      sl.dy = frameR2(dy0 + (c0y - c1y));
    } catch (err) {}
  }
  var frameEditOpaqueCache = {};
  var frameEditOpaquePending = {};
  function frameEditOpaqueEnsure(imgId, cb) {
    try {
      var id = String(imgId || '');
      if (!id) {
        if (cb) cb(null);
        return;
      }
      if (frameEditOpaqueCache[id]) {
        if (cb) cb(frameEditOpaqueCache[id]);
        return;
      }
      if (frameEditOpaquePending[id]) {
        if (cb) cb(null);
        return;
      }
      frameEditOpaquePending[id] = true;
      frameEditImageOpaqueRaw(id, function (res) {
        try {
          delete frameEditOpaquePending[id];
        } catch (e0) {}
        if (cb) cb(res || null);
      });
    } catch (err) {
      if (cb) cb(null);
    }
  }
  function frameEditImageOpaque(cb) {
    try {
      var big = frameEditSlotOf('big');
      var id = big && big.imgId ? String(big.imgId) : '';
      if (!id) {
        if (cb) cb(null);
        return;
      }
      frameEditOpaqueEnsure(id, cb);
    } catch (err) {
      if (cb) cb(null);
    }
  }
  function frameEditImageOpaqueRaw(id, cb) {
    try {
      var im = new Image();
      im.onload = function () {
        try {
          var iw = im.naturalWidth || im.width || 0;
          var ih = im.naturalHeight || im.height || 0;
          if (!iw || !ih) {
            if (cb) cb(null);
            return;
          }
          var k = Math.min(1, 360 / Math.max(iw, ih));
          var cw = Math.max(1, Math.round(iw * k));
          var ch = Math.max(1, Math.round(ih * k));
          var cv = document.createElement('canvas');
          cv.width = cw;
          cv.height = ch;
          var cx = cv.getContext('2d');
          cx.drawImage(im, 0, 0, cw, ch);
          var data = cx.getImageData(0, 0, cw, ch).data;
          var minX = cw,
            minY = ch,
            maxX = -1,
            maxY = -1;
          for (var y = 0; y < ch; y++)
            for (var x = 0; x < cw; x++)
              if (data[(y * cw + x) * 4 + 3] > 8) {
                if (x < minX) minX = x;
                if (x > maxX) maxX = x;
                if (y < minY) minY = y;
                if (y > maxY) maxY = y;
              }
          if (maxX < 0) {
            if (cb) cb(null);
            return;
          }
          var res = {
            fx: minX / cw,
            fy: minY / ch,
            fw: (maxX - minX + 1) / cw,
            fh: (maxY - minY + 1) / ch,
            ar: iw / ih
          };
          try {
            frameEditOpaqueCache[String(id)] = res;
          } catch (err) {}
          if (cb) cb(res);
        } catch (err) {
          if (cb) cb(null);
        }
      };
      im.onerror = function () {
        if (cb) cb(null);
      };
      im.src = '/api/pet/bubble-img.png?id=' + encodeURIComponent(id);
    } catch (err) {
      if (cb) cb(null);
    }
  }
  function frameEditOpaqueWarmup(kinds) {
    try {
      if (!frameEditDraft) return;
      var list = Array.isArray(kinds) ? kinds : ['big', 'small1', 'small2'];
      for (var i = 0; i < list.length; i++)
        (function (kind) {
          var sl = frameEditSlotOf(kind);
          if (!sl || sl.kind !== 'image' || !sl.imgId) return;
          if (frameEditOpaqueCache[String(sl.imgId)]) return;
          frameEditOpaqueEnsure(sl.imgId, function () {
            try {
              frameEditSelectionDraw();
            } catch (err) {}
          });
        })(list[i]);
    } catch (err) {}
  }
  function frameEditBigCenter() {
    return {
      x: FRAME_BOX.x + FRAME_BOX.w / 2,
      y: FRAME_BOX.y + FRAME_BOX.h / 2
    };
  }
  function frameEditImageContentCenter(slot, cb) {
    try {
      var rect = frameEditImageRectOf('big');
      if (!slot || slot.kind !== 'image' || !slot.imgId || !rect) {
        cb(null);
        return;
      }
      frameEditImageOpaque(function (box) {
        try {
          if (!box) {
            cb(null);
            return;
          }
          var bw = rect.w;
          var bh = rect.h;
          var dw = bw;
          var dh = bh;
          if (box.ar > bw / bh) dh = bw / box.ar;
          else dw = bh * box.ar;
          var ox = rect.x + (bw - dw) / 2;
          var oy = rect.y + (bh - dh) / 2;
          cb({
            x: ox + dw * (box.fx + box.fw / 2),
            y: oy + dh * (box.fy + box.fh / 2),
            w: dw * box.fw,
            h: dh * box.fh
          });
        } catch (err) {
          cb(null);
        }
      });
    } catch (err) {
      cb(null);
    }
  }
  function frameEditSvgContentBox(kind) {
    try {
      var svg = frameEditShapeBox ? frameEditShapeBox.querySelector('svg') : null;
      if (!svg) return null;
      var cls = kind === 'small1' ? '.dshwv-b1' : kind === 'small2' ? '.dshwv-b2' : '.dshwv-bshape';
      var el = svg.querySelector(cls);
      if (!el || !el.getBBox) return null;
      var b = el.getBBox();
      if (!b || !b.width || !b.height) return null;
      return {
        x: b.x,
        y: b.y,
        w: b.width,
        h: b.height
      };
    } catch (err) {
      return null;
    }
  }
  function frameEditShapeBoxOnCanvas(kind) {
    try {
      var svg = frameEditShapeBox ? frameEditShapeBox.querySelector('svg') : null;
      if (!svg) return null;
      var cls = kind === 'small1' ? '.dshwv-b1' : kind === 'small2' ? '.dshwv-b2' : '.dshwv-bshape';
      var el = svg.querySelector(cls);
      if (!el || !el.getBBox) return null;
      var b;
      try {
        b = el.getBBox();
      } catch (err) {
        return null;
      }
      if (!b || !b.width || !b.height) return null;
      var local = {
        x: b.x,
        y: b.y,
        w: b.width,
        h: b.height
      };
      var m = null;
      try {
        var c = el.transform && el.transform.baseVal ? el.transform.baseVal.consolidate() : null;
        if (c && c.matrix) m = c.matrix;
      } catch (err) {}
      if (!m) return local;
      var ident = m.a === 1 && m.b === 0 && m.c === 0 && m.d === 1 && m.e === 0 && m.f === 0;
      if (ident) return local;
      var xs = [],
        ys = [];
      var pts = [
        [b.x, b.y],
        [b.x + b.width, b.y],
        [b.x, b.y + b.height],
        [b.x + b.width, b.y + b.height]
      ];
      for (var i = 0; i < pts.length; i++) {
        var X = m.a * pts[i][0] + m.c * pts[i][1] + m.e;
        var Y = m.b * pts[i][0] + m.d * pts[i][1] + m.f;
        if (!isFinite(X) || !isFinite(Y)) return local;
        xs.push(X);
        ys.push(Y);
      }
      var minx = Math.min.apply(null, xs),
        maxx = Math.max.apply(null, xs);
      var miny = Math.min.apply(null, ys),
        maxy = Math.max.apply(null, ys);
      return {
        x: minx,
        y: miny,
        w: maxx - minx,
        h: maxy - miny
      };
    } catch (err) {
      return null;
    }
  }
  function frameEditCenterSlot(kind, cx, cy) {
    try {
      var sl = frameEditSlotOf(kind);
      if (!sl) return false;
      var t = frameEditBigCenter();
      sl.dx = frameR2((Number(sl.dx) || 0) + (t.x - cx));
      sl.dy = frameR2((Number(sl.dy) || 0) + (t.y - cy));
      return true;
    } catch (err) {
      return false;
    }
  }
  function frameEditAfterImport(kind) {
    try {
      if (!frameEditDraft) return;
      var sl = frameEditSlotOf(kind);
      if (!sl) return;
      var finish = function (c) {
        try {
          if (c) frameEditCenterSlot(kind, c.x, c.y);
          var leg = frameLegacySafe();
          var t = frameEditBigCenter();
          frameEditSetSafe(
            frameNormSafe({
              x: t.x - leg.w / 2,
              y: t.y - leg.h / 2,
              w: leg.w,
              h: leg.h
            })
          );
          frameEditMarkDirty();
          frameEditPreviewRefresh();
          frameEditSafeFieldsRefresh();
          frameEditSafeDraw();
        } catch (err) {}
      };
      if (sl.kind === 'image') {
        var keepDx = Number(sl.dx) || 0;
        var keepDy = Number(sl.dy) || 0;
        sl.dx = 0;
        sl.dy = 0;
        frameEditImageContentCenter(sl, function (c) {
          try {
            if (c) {
              var t0 = frameEditBigCenter();
              sl.dx = frameR2(t0.x - c.x);
              sl.dy = frameR2(t0.y - c.y);
            } else {
              sl.dx = keepDx;
              sl.dy = keepDy;
            }
          } catch (err) {}
          finish(null);
        });
        return;
      }
      var gb = frameEditSvgContentBox(kind);
      if (gb) {
        var box = frameSlotBox(frameEditDraft, kind);
        var sc = isFinite(sl.scale) && Number(sl.scale) > 0 ? Number(sl.scale) : 1;
        var bcx = box.x + box.w / 2;
        var bcy = box.y + box.h / 2;
        var gc = {
          x: gb.x + gb.w / 2,
          y: gb.y + gb.h / 2
        };
        var tgt = frameEditBigCenter();
        sl.dx = frameR2(tgt.x - (bcx + (gc.x - bcx) * sc));
        sl.dy = frameR2(tgt.y - (bcy + (gc.y - bcy) * sc));
      }
      finish(null);
    } catch (err) {}
  }
  function frameEditTextApply(tb) {
    try {
      if (!tb) return;
      var st = frameTextStyleOf(frameEditDraft);
      if (!st) {
        tb.style.left = '';
        tb.style.top = '';
        tb.style.width = '';
        tb.style.height = '';
        try {
          tb.classList.remove('dshwv-textsafe');
        } catch (err) {}
        return;
      }
      tb.style.left = st.left;
      tb.style.top = st.top;
      tb.style.width = st.width;
      tb.style.height = st.height;
      try {
        tb.classList.add('dshwv-textsafe');
      } catch (err) {}
    } catch (err) {}
  }
  function frameEditSlotAt(target) {
    try {
      if (!target || !target.closest) return '';
      if (target.closest('.dshwv-b1')) return 'small1';
      if (target.closest('.dshwv-b2')) return 'small2';
      if (target.closest('.dshwv-bshape')) return 'big';
    } catch (err) {}
    return '';
  }
  function frameEditStageDown(e) {
    try {
      var sm = frameEditSafeHandleAt(e.target);
      if (sm) {
        try {
          e.preventDefault();
          e.stopPropagation();
        } catch (err) {}
        frameEditSafeDragBegin(sm, e.clientX, e.clientY);
        return;
      }
      var kind = frameEditSlotAt(e.target);
      if (!kind) return;
      try {
        e.preventDefault();
        e.stopPropagation();
      } catch (err) {}
      frameEditDragBegin(kind, e.clientX, e.clientY);
    } catch (err) {}
  }
  function frameEditDragBegin(kind, clientX, clientY) {
    try {
      var sl = frameEditSlotOf(kind);
      if (!sl || !frameEditDraft) return;
      if (frameEditSel !== kind) {
        frameEditSel = kind;
        frameEditSlotsRefresh();
        frameEditAttrsBuild();
      }
      frameEditDrag = {
        slot: kind,
        x0: clientX,
        y0: clientY,
        dx0: Number(sl.dx) || 0,
        dy0: Number(sl.dy) || 0,
        u: frameEditU > 0 ? frameEditU : 1
      };
      frameEditDragMoveTo(clientX, clientY);
    } catch (err) {}
  }
  function frameEditDragMoveTo(clientX, clientY) {
    try {
      if (!frameEditDrag || !frameEditDraft) return;
      var d = frameEditDrag;
      var sl = frameEditSlotOf(d.slot);
      if (!sl) return;
      var dx = d.dx0 + (clientX - d.x0) / d.u;
      var dy = d.dy0 + (clientY - d.y0) / d.u;
      var cl = frameClampSlotOffsetFor(sl, frameSlotBox(frameEditDraft, d.slot), dx, dy);
      sl.dx = frameR2(cl.dx);
      sl.dy = frameR2(cl.dy);
      frameEditMarkDirty();
      frameEditPreviewRefresh();
      frameEditFieldsRefresh();
      frameEditMoveFieldsRefresh();
    } catch (err) {}
  }
  function frameEditDragEnd() {
    frameEditDrag = null;
  }
  function frameEditStageMove(e) {
    if (frameEditSafeDrag) {
      try {
        e.preventDefault();
      } catch (err) {}
      frameEditSafeDragMoveTo(e.clientX, e.clientY);
      return;
    }
    if (!frameEditDrag) return;
    try {
      e.preventDefault();
    } catch (err) {}
    frameEditDragMoveTo(e.clientX, e.clientY);
  }
  function frameEditStageUp() {
    frameEditDragEnd();
    frameEditSafeDragEnd();
  }
  function frameEditApplyGeometry(kinds, mutate) {
    try {
      for (var i = 0; i < kinds.length; i++) {
        var sl = frameEditSlotOf(kinds[i]);
        if (!sl) continue;
        mutate(sl, kinds[i]);
        var cl = frameClampSlotOffsetFor(
          sl,
          frameSlotBox(frameEditDraft, kinds[i]),
          Number(sl.dx) || 0,
          Number(sl.dy) || 0
        );
        sl.dx = frameR2(cl.dx);
        sl.dy = frameR2(cl.dy);
      }
      frameEditPreviewRefresh();
      frameEditFieldsRefresh();
      frameEditMoveFieldsRefresh();
    } catch (err) {}
  }
  function frameEditSetScale(v) {
    var n = frameClampNum(v, 0.2, 4);
    var kinds = frameEditTargets();
    for (var i = 0; i < kinds.length; i++) frameEditScaleAboutContent(kinds[i], n);
    frameEditApplyGeometry(kinds, function (sl) {
      sl.scale = frameR2(n);
    });
    frameEditMarkDirty();
  }
  function frameEditNudgeScale(delta) {
    var sl = frameEditSlotOf(frameEditTargets()[0]);
    var cur = sl && isFinite(sl.scale) ? Number(sl.scale) : 1;
    frameEditSetScale(cur + delta);
  }
  function frameEditSetOffset(axis, v) {
    var n = frameClampNum(v, -FRAME_W, FRAME_W);
    frameEditApplyGeometry(frameEditTargets(), function (sl) {
      if (axis === 'y') sl.dy = frameR2(n);
      else sl.dx = frameR2(n);
    });
    frameEditMarkDirty();
  }
  function frameEditSetSlotOn(kind, on) {
    try {
      if (kind === 'big') {
        dshwvToast('大泡泡不可删除（它承载全部内容）', 'no');
        return;
      }
      var sl = frameEditSlotOf(kind);
      if (!sl) return;
      sl.on = on !== false;
      frameEditMarkDirty();
      frameEditSlotsRefresh();
      frameEditPreviewRefresh();
      frameEditAttrsBuild();
    } catch (err) {}
  }
  function frameEditPaintCommon(key) {
    var kinds = frameEditTargets();
    var has = false,
      same = true,
      val = null;
    for (var i = 0; i < kinds.length; i++) {
      var sl = frameEditSlotOf(kinds[i]);
      if (!sl || !sl.paint) continue;
      var v = sl.paint[key];
      if (!has) {
        val = v;
        has = true;
      } else if (String(v) !== String(val)) same = false;
    }
    return {
      same: same,
      val: val,
      has: has
    };
  }
  function frameEditSetPaint(key, val) {
    try {
      var kinds = frameEditTargets();
      for (var i = 0; i < kinds.length; i++) {
        var sl = frameEditSlotOf(kinds[i]);
        if (sl && sl.paint) sl.paint[key] = val;
      }
      frameEditMarkDirty();
      frameEditPreviewRefresh();
    } catch (err) {}
  }
  function framePresetCodeFor(kind, preset) {
    try {
      var p = preset === 'roundrect' || preset === 'zigzag' ? preset : 'classic';
      if (kind === 'big') {
        var d = p === 'classic' ? FRAME_CLASSIC_BIG_D : framePresetBoxD(p);
        return d ? '<path d="' + d + '"/>' : '';
      }
      var base = FRAME_CLASSIC_SMALL[kind === 'small2' ? 1 : 0];
      if (!base) return '';
      if (p === 'classic')
        return (
          '<ellipse cx="' +
          frameNumStr(base.cx) +
          '" cy="' +
          frameNumStr(base.cy) +
          '" rx="' +
          frameNumStr(base.rx) +
          '" ry="' +
          frameNumStr(base.ry) +
          '"/>'
        );
      var d2 = framePresetBoxD(p);
      if (!d2) return '';
      var bcx = FRAME_BOX.x + FRAME_BOX.w / 2;
      var bcy = FRAME_BOX.y + FRAME_BOX.h / 2;
      var kx = base.rx / (FRAME_BOX.w / 2);
      var ky = base.ry / (FRAME_BOX.h / 2);
      return (
        '<g transform="translate(' +
        frameNumStr(base.cx) +
        ' ' +
        frameNumStr(base.cy) +
        ') scale(' +
        frameNumStr(kx) +
        ' ' +
        frameNumStr(ky) +
        ') translate(' +
        frameNumStr(-bcx) +
        ' ' +
        frameNumStr(-bcy) +
        ')"><path d="' +
        d2 +
        '"/></g>'
      );
    } catch (err) {
      return '';
    }
  }
  function frameEditSetPreset(preset) {
    try {
      var v = FRAME_PRESETS.indexOf(preset) >= 0 ? preset : 'classic';
      var kinds = frameEditTargets();
      for (var i = 0; i < kinds.length; i++) {
        var sl = frameEditSlotOf(kinds[i]);
        if (!sl) continue;
        sl.svgPreset = v;
        sl.svgCode = framePresetCodeFor(kinds[i], v);
      }
      frameEditMarkDirty();
      frameEditAttrsBuild();
      frameEditPreviewRefresh();
      frameEditAfterImport('big');
      frameEditSafeFieldsRefresh();
    } catch (err) {}
  }
  function frameEditSetKind(kind) {
    try {
      var k = kind === 'image' ? 'image' : 'svg';
      var kinds = frameEditTargets();
      for (var i = 0; i < kinds.length; i++) {
        var sl = frameEditSlotOf(kinds[i]);
        if (sl) sl.kind = k;
      }
      frameEditMarkDirty();
      frameEditPreviewRefresh();
    } catch (err) {}
  }
  function frameEditImageRows(commonOf, host) {
    try {
      var kinds = frameEditTargets();
      var into = host || frameEditAttrsEl;
      function setAll(field, val) {
        for (var i = 0; i < kinds.length; i++) {
          var sl = frameEditSlotOf(kinds[i]);
          if (sl) sl[field] = val;
        }
        frameEditMarkDirty();
        frameEditPreviewRefresh();
      }
      var idCom = commonOf('imgId');
      var curId = idCom.same ? idCom.val : '';
      var picRow = frameEditRowIn(into, '图片');
      var sel = document.createElement('select');
      sel.className = 'dshwv-feinp';
      sel.style.flex = '1 1 140px';
      sel.title = '从图片库里选（内置图 + 你自己上传的）';
      function fillSel() {
        sel.innerHTML = '';
        var o0 = document.createElement('option');
        o0.value = '';
        o0.textContent = '（未选择）';
        sel.appendChild(o0);
        for (var i = 0; i < bubbleImgList.length; i++) {
          var o = document.createElement('option');
          o.value = bubbleImgList[i].id;
          o.textContent = bubbleImgList[i].name || bubbleImgList[i].id;
          sel.appendChild(o);
        }
        if (curId) sel.value = curId;
      }
      fillSel();
      if (!bubbleImgList.length)
        loadBubbleImgs(function () {
          try {
            fillSel();
          } catch (err) {}
        });
      sel.addEventListener('change', function () {
        setAll('imgId', sel.value);
        frameEditImageThumbSync();
        frameEditAfterImport('big');
        frameEditSafeFieldsRefresh();
      });
      picRow.appendChild(sel);
      var upInput = document.createElement('input');
      upInput.type = 'file';
      upInput.accept = 'image/png,image/gif';
      upInput.style.display = 'none';
      var upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'dshwv-fechip';
      upBtn.textContent = '上传新图';
      upBtn.title = '直接上传（保持原比例，GIF 动图也能用）';
      var fileAction = 'upload';
      upBtn.addEventListener('click', function (e) {
        try {
          e.stopPropagation();
        } catch (err) {}
        fileAction = 'upload';
        upInput.value = '';
        try {
          upInput.click();
        } catch (err) {}
      });
      upInput.addEventListener('change', function () {
        try {
          var f = upInput.files && upInput.files[0];
          if (!f) return;
          if (fileAction === 'crop') {
            var isGif = /\.gif$/i.test(String(f.name || '')) || String(f.type || '').toLowerCase() === 'image/gif';
            if (isGif)
              try {
                dshwvToast('GIF 动图不能用裁剪窗口（会丢动画），已改为直接上传', 'ok', 2600);
              } catch (err) {}
            else {
              var frc = new FileReader();
              frc.onload = function () {
                openCropModal(String(frc.result || ''), f.name, 'bubble-img', function (newId) {
                  if (newId) setAll('imgId', newId);
                  curId = newId || curId;
                  frameEditAfterImport('big');
                  frameEditAttrsBuild();
                });
              };
              frc.readAsDataURL(f);
              return;
            }
          }
          var before = {};
          for (var i = 0; i < bubbleImgList.length; i++) before[bubbleImgList[i].id] = 1;
          bubbleUploadImg(f, function (ok) {
            if (!ok) {
              try {
                dshwvToast('上传失败（只支持 PNG / GIF）', 'no');
              } catch (err) {}
              return;
            }
            var newId = '';
            for (var j = 0; j < bubbleImgList.length; j++)
              if (!before[bubbleImgList[j].id]) {
                newId = bubbleImgList[j].id;
                break;
              }
            if (!newId && bubbleImgList.length) newId = bubbleImgList[bubbleImgList.length - 1].id;
            if (newId) setAll('imgId', newId);
            curId = newId;
            frameEditAfterImport('big');
            frameEditAttrsBuild();
          });
        } catch (err) {}
      });
      picRow.appendChild(upBtn);
      picRow.appendChild(upInput);
      frameEditImageThumbSync = function () {};
      var scComN = Number(commonOf('imgScale').val);
      if (!isFinite(scComN) || scComN <= 0) scComN = 1;
      var scRow = frameEditRowIn(into, '缩放');
      var scR = document.createElement('input');
      scR.type = 'range';
      scR.className = 'dshwv-range';
      scR.min = '0.1';
      scR.max = '6';
      scR.step = '0.05';
      scR.value = String(scComN);
      scR.title = '图片缩放（0.1–6）';
      var scT = document.createElement('span');
      scT.className = 'dshwv-volpct';
      scT.textContent = frameR2(scComN) + '×';
      scR.addEventListener('input', function () {
        scT.textContent = frameR2(Number(scR.value)) + '×';
        var val = frameClampNum(Number(scR.value), 0.1, 6);
        var ks = frameEditTargets();
        for (var qi = 0; qi < ks.length; qi++) frameEditScaleAboutContent(ks[qi], val, 'imgScale');
        setAll('imgScale', val);
      });
      scRow.appendChild(scR);
      scRow.appendChild(scT);
      var opComN = Number(commonOf('imgOpacity').val);
      if (!isFinite(opComN)) opComN = 1;
      var opRow = frameEditRowIn(into, '透明度');
      var opR = document.createElement('input');
      opR.type = 'range';
      opR.className = 'dshwv-range';
      opR.min = '0';
      opR.max = '100';
      opR.step = '1';
      opR.value = String(Math.round(opComN * 100));
      var opT = document.createElement('span');
      opT.className = 'dshwv-volpct';
      opT.textContent = opR.value + '%';
      opR.addEventListener('input', function () {
        opT.textContent = opR.value + '%';
        setAll('imgOpacity', frameClampNum(Number(opR.value) / 100, 0, 1));
      });
      opRow.appendChild(opR);
      opRow.appendChild(opT);
    } catch (err) {}
  }
  var frameEditImageThumbSync = function () {};
  function frameEditSetTextColor(css) {
    try {
      frameEditDraft.textColor = frameColor(css, '');
      frameEditMarkDirty();
      frameEditPreviewRefresh();
    } catch (err) {}
  }
  function frameEditDrop(curText, opts, onPick) {
    var wrap = document.createElement('div');
    wrap.className = 'dshwv-rgbwrap';
    var head = document.createElement('button');
    head.type = 'button';
    head.className = 'dshwv-rgbhead';
    head.textContent = curText;
    wrap.appendChild(head);
    var menu = document.createElement('div');
    menu.className = 'dshwv-rgbmenu';
    for (var i = 0; i < opts.length; i++)
      (function (o) {
        var it = document.createElement('div');
        it.className = 'dshwv-rgbopt';
        it.textContent = o[1];
        it.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          menu.classList.remove('dshwv-rgbopen');
          bubbleRgbOpenMenu = null;
          try {
            onPick(o[0]);
          } catch (err) {}
        });
        menu.appendChild(it);
      })(opts[i]);
    wrap.appendChild(menu);
    head.addEventListener('click', function (e) {
      try {
        e.stopPropagation();
      } catch (err) {}
      if (bubbleRgbOpenMenu === menu) {
        menu.classList.remove('dshwv-rgbopen');
        bubbleRgbOpenMenu = null;
        return;
      }
      if (bubbleRgbOpenMenu) bubbleRgbOpenMenu.classList.remove('dshwv-rgbopen');
      menu.classList.add('dshwv-rgbopen');
      bubbleRgbOpenMenu = menu;
    });
    return wrap;
  }
  function frameEditSlotsRefresh() {
    try {
      if (!frameEditSlotsEl || !frameEditDraft) return;
      frameEditSlotsEl.innerHTML = '';
      var defs = [
        ['all', '全选'],
        ['big', '大泡泡'],
        ['small1', '小泡泡1'],
        ['small2', '小泡泡2']
      ];
      for (var i = 0; i < defs.length; i++)
        (function (kind, label) {
          var b = document.createElement('button');
          b.type = 'button';
          b.className = 'dshwv-feslot' + (frameEditSel === kind ? ' dshwv-feslot-on' : '');
          var sl = frameEditSlotOf(kind);
          var off = kind !== 'big' && kind !== 'all' && sl && sl.on === false;
          if (off) b.className += ' dshwv-feslot-off';
          b.textContent = label + (off ? '（已删除）' : '');
          b.addEventListener('click', function (e) {
            try {
              e.stopPropagation();
            } catch (err) {}
            frameEditSel = kind;
            frameEditSlotsRefresh();
            frameEditAttrsBuild();
            frameEditSelectionDraw();
          });
          frameEditSlotsEl.appendChild(b);
        })(defs[i][0], defs[i][1]);
    } catch (err) {}
  }
  function frameEditRowIn(host, label) {
    var row = document.createElement('div');
    row.className = 'dshwv-ferow';
    var lb = document.createElement('span');
    lb.className = 'dshwv-felab';
    lb.textContent = label || '';
    row.appendChild(lb);
    (host || frameEditAttrsEl).appendChild(row);
    return row;
  }
  function frameEditNoteIn(host, text) {
    var n = document.createElement('div');
    n.className = 'dshwv-fenote';
    n.textContent = text;
    (host || frameEditAttrsEl).appendChild(n);
    return n;
  }
  function frameEditNote(text) {
    return frameEditNoteIn(frameEditAttrsEl, text);
  }
  var frameEditFoldOpen = {
    shape: true,
    look: false
  };
  function frameEditFold(key, label, summaryText) {
    var e = dshwvFoldEntry(frameEditAttrsEl, label, {
      first: false,
      summary: summaryText || '',
      onRowClick: function (willOpen) {
        frameEditFoldOpen[key] = !!willOpen;
      }
    });
    try {
      e.body.style.paddingLeft = '0';
    } catch (err) {}
    if (frameEditFoldOpen[key])
      try {
        collapseSet(e.body, true, true);
      } catch (err) {}
    return e.body;
  }
  function frameEditCheck(row, key, title) {
    var c = document.createElement('input');
    c.type = 'checkbox';
    c.className = 'dshwv-check';
    var com = frameEditPaintCommon(key);
    c.checked = com.val !== false;
    if (!com.same)
      try {
        c.indeterminate = true;
      } catch (err) {}
    c.title = com.same ? title || '' : '所选槽位当前不一致；改动会同时写入它们';
    c.addEventListener('change', function () {
      frameEditSetPaint(key, c.checked === true);
    });
    row.appendChild(c);
    return c;
  }
  function frameEditColor(row, key, defColor) {
    var inp = document.createElement('input');
    inp.type = 'color';
    inp.className = 'dshwv-colnat';
    var com = frameEditPaintCommon(key);
    var v = String(com.val == null ? '' : com.val);
    inp.value = /^#[0-9a-fA-F]{6}$/.test(v) ? v : defColor;
    if (!/^#[0-9a-fA-F]{6}$/.test(v))
      try {
        inp.title = '当前值不是 #rrggbb（' + v + '），选色后会替换它';
      } catch (err) {}
    inp.addEventListener('input', function () {
      frameEditSetPaint(key, inp.value);
    });
    inp.addEventListener('change', function () {
      frameEditSetPaint(key, inp.value);
    });
    row.appendChild(inp);
    return inp;
  }
  function frameEditAlpha(row, key, label) {
    var r = document.createElement('input');
    r.type = 'range';
    r.className = 'dshwv-range';
    r.min = '0';
    r.max = '100';
    r.step = '1';
    var com = frameEditPaintCommon(key);
    var n = Number(com.val);
    if (!isFinite(n)) n = 1;
    r.value = String(Math.round(n * 100));
    var pct = document.createElement('span');
    pct.className = 'dshwv-volpct';
    pct.textContent = r.value + '%';
    r.title = label || '';
    r.addEventListener('input', function () {
      pct.textContent = r.value + '%';
      frameEditSetPaint(key, frameClampNum(Number(r.value) / 100, 0, 1));
    });
    row.appendChild(r);
    row.appendChild(pct);
    return r;
  }
  function frameEditAttrsFade() {
    try {
      if (!frameEditAttrsEl) return;
      frameEditAttrsEl.classList.remove('dshwv-fefade');
      try {
        frameEditAttrsEl.offsetWidth;
      } catch (err) {}
      frameEditAttrsEl.classList.add('dshwv-fefade');
    } catch (err) {}
  }
  function frameEditAttrsBuild() {
    try {
      if (!frameEditAttrsEl || !frameEditDraft) return;
      frameEditAttrsEl.innerHTML = '';
      var hasBig = frameEditHasBig();
      var kinds = frameEditTargets();
      function commonOf(key) {
        var has = false,
          same = true,
          val = '';
        for (var i = 0; i < kinds.length; i++) {
          var sl = frameEditSlotOf(kinds[i]);
          if (!sl) continue;
          var v = String(sl[key] == null ? '' : sl[key]);
          if (!has) {
            val = v;
            has = true;
          } else if (v !== val) same = false;
        }
        return {
          same: same,
          val: val
        };
      }
      var presetNameOf = {
        classic: '经典椭圆',
        roundrect: '圆角矩形',
        zigzag: '方形锯齿',
        custom: '自定义代码'
      };
      var lookBody = null;
      var com0 = commonOf('svgPreset');
      var shapeSummary =
        curMode === 'image' ? '图片' : presetNameOf[com0.same ? com0.val || 'classic' : 'classic'] || '';
      if (curMode === 'mix') shapeSummary = '混合模式';
      var modeRow = document.createElement('div');
      modeRow.className = 'dshwv-ferow';
      modeRow.style.cssText =
        'display:flex;width:100%;box-sizing:border-box;gap:0;margin:0 0 6px;border:1px solid rgba(108,73,63,.4);border-radius:6px;overflow:hidden';
      frameEditAttrsEl.appendChild(modeRow);
      var curMode = 'svg';
      var modeSeen = '';
      for (var mi = 0; mi < kinds.length; mi++) {
        var msl = frameEditSlotOf(kinds[mi]);
        if (!msl) continue;
        var mk = msl.kind === 'image' ? 'image' : 'svg';
        if (!modeSeen) {
          modeSeen = mk;
          curMode = mk;
        } else if (modeSeen !== mk) curMode = 'mix';
      }
      frameEditSafeSection();
      var shapeBody = frameEditFold('shape', '形状与内容', shapeSummary);
      if (curMode === 'image') lookBody = shapeBody;
      var svgChip = document.createElement('button');
      svgChip.type = 'button';
      svgChip.className = 'dshwv-fechip' + (curMode === 'svg' ? ' dshwv-fechip-on' : '');
      svgChip.style.cssText =
        'flex:1 1 0;min-width:0;border:0;border-radius:0;padding:5px 0;text-align:center;font-size:12px;background:' +
        (curMode === 'svg' ? '#a3444b' : '#fff') +
        ';color:' +
        (curMode === 'svg' ? '#fff' : '#503735');
      svgChip.textContent = 'SVG代码';
      svgChip.title = '用矢量形状（预设 / 自定义代码）';
      svgChip.addEventListener('click', function (e) {
        try {
          e.stopPropagation();
        } catch (err) {}
        frameEditSetKind('svg');
        frameEditAttrsBuild();
      });
      modeRow.appendChild(svgChip);
      var imgChip = document.createElement('button');
      imgChip.type = 'button';
      imgChip.className = 'dshwv-fechip' + (curMode === 'image' ? ' dshwv-fechip-on' : '');
      imgChip.style.cssText =
        'flex:1 1 0;min-width:0;border:0;border-left:1px solid rgba(108,73,63,.4);border-radius:0;padding:5px 0;text-align:center;font-size:12px;background:' +
        (curMode === 'image' ? '#a3444b' : '#fff') +
        ';color:' +
        (curMode === 'image' ? '#fff' : '#503735');
      imgChip.textContent = '图片导入';
      imgChip.title = '这个槽位放一张图片（内置图库或自己上传）';
      imgChip.addEventListener('click', function (e) {
        try {
          e.stopPropagation();
        } catch (err) {}
        frameEditSetKind('image');
        frameEditAttrsBuild();
      });
      modeRow.appendChild(imgChip);
      if (curMode === 'mix') frameEditNote('所选槽位的模式不一致；点上面任一模式会把它们统一。');
      if (curMode !== 'image') {
        var pCom = commonOf('svgPreset');
        var nameOf = {
          classic: '经典椭圆',
          roundrect: '圆角矩形',
          zigzag: '方形锯齿',
          custom: '自定义（见下方代码）'
        };
        var presetKey = pCom.same ? pCom.val || 'classic' : 'classic';
        var row = frameEditRowIn(shapeBody, '预设');
        row.appendChild(
          frameEditDrop(
            nameOf[presetKey] || nameOf.classic,
            [
              ['classic', nameOf.classic],
              ['roundrect', nameOf.roundrect],
              ['zigzag', nameOf.zigzag]
            ],
            function (v) {
              frameEditSetPreset(v);
            }
          )
        );
        if (!pCom.same) {
          var mixTag = document.createElement('span');
          mixTag.className = 'dshwv-fenote';
          mixTag.style.margin = '0';
          mixTag.textContent = '所选槽位不一致，选一次即统一';
          row.appendChild(mixTag);
        }
        var codeRow = frameEditRowIn(shapeBody, 'SVG 代码');
        var code = document.createElement('textarea');
        code.className = 'dshwv-fecode';
        code.spellcheck = false;
        var cCom = commonOf('svgCode');
        code.value = cCom.same ? cCom.val : '';
        code.placeholder = '<path d="M 100 100 L 900 100 L 900 400 L 100 400 Z"/>';
        function codeApply(rewrite) {
          var clean = frameSvgClean(code.value);
          if (rewrite) code.value = clean;
          for (var ci = 0; ci < kinds.length; ci++) {
            var csl = frameEditSlotOf(kinds[ci]);
            if (csl) csl.svgCode = clean;
          }
          frameEditMarkDirty();
          frameEditPreviewRefresh();
        }
        code.addEventListener('input', function () {
          codeApply(false);
        });
        code.addEventListener('change', function () {
          codeApply(true);
          frameEditAfterImport(frameEditSel === 'small1' ? 'small1' : frameEditSel === 'small2' ? 'small2' : 'big');
          frameEditSafeFieldsRefresh();
        });
        codeRow.appendChild(code);
      } else frameEditImageRows(commonOf, shapeBody);
      if (curMode !== 'image') {
        lookBody = frameEditFold(
          'look',
          '外观',
          (function () {
            var c = frameEditPaintCommon('lineW');
            return (isFinite(Number(c.val)) ? Number(c.val) : 18) + 'px 描边';
          })()
        );
        var bgRow = frameEditRowIn(lookBody, '底色');
        frameEditCheck(bgRow, 'bgOn', '关掉 = 形状内部透明');
        frameEditColor(bgRow, 'bg', '#FFF8ED');
        frameEditAlpha(bgRow, 'bgAlpha', '底色透明度');
        var lnRow = frameEditRowIn(lookBody, '描边');
        frameEditCheck(lnRow, 'lineOn', '关掉 = 没有描边');
        frameEditColor(lnRow, 'line', '#503735');
        var wInp = document.createElement('input');
        wInp.type = 'number';
        wInp.className = 'dshwv-fenum';
        wInp.min = '0';
        wInp.max = '120';
        wInp.step = '1';
        var wCom = frameEditPaintCommon('lineW');
        wInp.value = String(isFinite(Number(wCom.val)) ? Number(wCom.val) : 18);
        wInp.title = '描边粗细（0–120）';
        wInp.addEventListener('input', function () {
          frameEditSetPaint('lineW', frameClampNum(Number(wInp.value), 0, 120));
        });
        lnRow.appendChild(wInp);
        frameEditAlpha(lnRow, 'lineAlpha', '描边透明度');
        var dashRow = frameEditRowIn(lookBody, '虚线');
        frameEditCheck(dashRow, 'dashOn', '描边改成虚线');
        var dashInp = document.createElement('input');
        dashInp.type = 'text';
        dashInp.className = 'dshwv-fetext';
        var dCom = frameEditPaintCommon('dash');
        dashInp.value = String(dCom.val == null ? '0' : dCom.val);
        dashInp.placeholder = '例如 18 12';
        dashInp.title = '描边虚线样式：数字 + 空格/逗号（如 18 12）';
        dashInp.addEventListener('input', function () {
          var v = String(dashInp.value || '').trim();
          if (!/^[0-9][0-9.,\s]*$/.test(v)) return;
          frameEditSetPaint('dash', v.slice(0, 40));
        });
        dashRow.appendChild(dashInp);
        if (hasBig);
      }
      if (curMode !== 'image') {
        var sizeBody = lookBody;
        var scRow = frameEditRowIn(sizeBody, '缩放');
        var scRange = document.createElement('input');
        scRange.type = 'range';
        scRange.className = 'dshwv-range';
        scRange.min = '0.2';
        scRange.max = '4';
        scRange.step = '0.05';
        var sl0 = frameEditSlotOf(frameEditTargets()[0]);
        scRange.value = String(sl0 && isFinite(sl0.scale) ? Number(sl0.scale) : 1);
        scRange.title = '等比缩放（以泡泡中心为基准）';
        scRange.addEventListener('input', function () {
          frameEditSetScale(Number(scRange.value));
        });
        var scNum = document.createElement('input');
        scNum.type = 'number';
        scNum.className = 'dshwv-fenum';
        scNum.min = '0.2';
        scNum.max = '4';
        scNum.step = '0.05';
        scNum.value = scRange.value;
        scNum.title = '等比缩放（0.2–4）';
        scNum.addEventListener('input', function () {
          frameEditSetScale(Number(scNum.value));
        });
        var minus = document.createElement('button');
        minus.type = 'button';
        minus.className = 'dshwv-fechip';
        minus.textContent = '−';
        minus.title = '缩小 0.1';
        minus.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          frameEditNudgeScale(-0.1);
        });
        var plus = document.createElement('button');
        plus.type = 'button';
        plus.className = 'dshwv-fechip';
        plus.textContent = '＋';
        plus.title = '放大 0.1';
        plus.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          frameEditNudgeScale(0.1);
        });
        scRow.appendChild(minus);
        scRow.appendChild(scRange);
        scRow.appendChild(scNum);
        scRow.appendChild(plus);
      }
      if (frameEditSel === 'small1' || frameEditSel === 'small2') {
        var slx = frameEditSlotOf(frameEditSel);
        var miscBody = lookBody || (lookBody = frameEditFold('look', '外观', ''));
        var onRow = frameEditRowIn(miscBody, '小泡泡');
        var onBtn = document.createElement('button');
        onBtn.type = 'button';
        onBtn.className = 'dshwv-fechip';
        var hidden = !!(slx && slx.on === false);
        onBtn.textContent = hidden ? '恢复这个小泡泡' : '删除这个小泡泡';
        onBtn.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          frameEditSetSlotOn(frameEditSel, hidden);
        });
        onRow.appendChild(onBtn);
      }
      if (hasBig) {
        var txBody = miscBody || lookBody || (lookBody = frameEditFold('look', '外观', ''));
        var txRow = frameEditRowIn(txBody, '文字默认色');
        var txInp = document.createElement('input');
        txInp.type = 'color';
        txInp.className = 'dshwv-colnat';
        txInp.value = /^#[0-9a-fA-F]{6}$/.test(String(frameEditDraft.textColor || ''))
          ? String(frameEditDraft.textColor)
          : '#503735';
        txInp.addEventListener('input', function () {
          frameEditSetTextColor(txInp.value);
        });
        txInp.addEventListener('change', function () {
          frameEditSetTextColor(txInp.value);
        });
        txRow.appendChild(txInp);
        var txDef = document.createElement('button');
        txDef.type = 'button';
        txDef.className = 'dshwv-fechip';
        txDef.textContent = '默认';
        txDef.title = '清掉框级文字色（回到 #503735）';
        txDef.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          frameEditSetTextColor('');
          frameEditAttrsBuild();
        });
        txRow.appendChild(txDef);
      }
      frameEditFields = {
        scRange: scRange,
        scNum: scNum
      };
      frameEditFieldsRefresh();
      frameEditAttrsFade();
    } catch (err) {}
  }
  var frameEditSafeFields = null;
  var frameEditMoveFields = null;
  var frameEditSafeOpen = false;
  function frameEditSafeSection() {
    try {
      if (!frameEditSafeRow) {
        frameEditSafeRow = document.createElement('div');
        frameEditSafeRow.className = 'dshwv-fesafewrap';
      }
      frameEditSafeRow.style.cssText = 'display:block;width:100%;box-sizing:border-box;margin:0 0 6px';
      if (frameEditAttrsEl) frameEditAttrsEl.appendChild(frameEditSafeRow);
      if (!frameEditDraft) return;
      frameEditSafeRow.innerHTML = '';
      frameEditSafeFields = null;
      frameEditMoveFields = null;
      frameNormSafe(frameEditDraft.safe);
      var e = dshwvFoldEntry(frameEditSafeRow, '内容显示范围与位移', {
        first: true,
        summary: '',
        onRowClick: function (willOpen) {
          frameEditSafeOpen = !!willOpen;
        },
        titleTail: '（内容显示范围 = 文字只会落在这个矩形里；位移 = 这个槽位的 x/y 微调）'
      });
      try {
        var autoBtnTop = document.createElement('button');
        autoBtnTop.type = 'button';
        autoBtnTop.className = 'dshwv-fechip';
        autoBtnTop.textContent = '自动估算';
        autoBtnTop.title =
          '按你定的规则重算：量出内容的包围盒 → 中心对准原本大泡泡的中心 → 内容显示范围取原本大泡泡的大小';
        autoBtnTop.addEventListener('click', function (ev) {
          try {
            ev.stopPropagation();
          } catch (err) {}
          frameEditAfterImport('big');
          frameEditSafeFieldsRefresh();
        });
        try {
          e.row.insertBefore(autoBtnTop, e.summary);
        } catch (err) {
          e.row.appendChild(autoBtnTop);
        }
      } catch (err) {}
      if (frameEditSafeOpen)
        try {
          collapseSet(e.body, true, true);
        } catch (err) {}
      try {
        e.body.style.paddingLeft = '0';
      } catch (err) {}
      var safeHelpText =
        '<div class="dshwv-help-title">内容显示范围与位移</div><div>· <b>内容显示范围</b>：文字只会落在这个矩形里（只管大泡泡）。预览里拖它的<b>内部</b>可移动、拖 <b>8 个方块</b>可缩放；方向键 1 / Shift 10 / Alt 0.2；靠近中线·边缘·其它泡泡时吸附（6）</div><div>· 「自动估算」按当前形状找一块尽量大的干净区域；失败或用不上时回落默认（也能当“重置”用）</div><div>· <b>位移</b>：这个槽位的 x/y（画布单位），与拖动等价；会被钳制在“完全留在可显示范围内”</div><div>· 形状在它轮廓外的那圈照旧可直接拖（两者各占各的区域，不需要切换）</div><div>· 预览用的是你「首次点击」的真实内容；虚线框 = 当前选中的槽位</div>';
      var safeDot = dshwvAskDot(safeHelpText);
      try {
        safeDot.addEventListener('click', function (ev) {
          try {
            ev.stopPropagation();
          } catch (e2) {}
        });
      } catch (err) {}
      e.row.appendChild(safeDot);
      var rowA = document.createElement('div');
      rowA.className = 'dshwv-ferow';
      rowA.style.width = '100%';
      var rowALab = document.createElement('span');
      rowALab.className = 'dshwv-felab';
      rowALab.style.flex = '0 0 auto';
      rowALab.textContent = '内容显示范围：';
      rowA.appendChild(rowALab);
      var fields = {};
      var defs = [
        ['x', 'x'],
        ['y', 'y'],
        ['w', '宽'],
        ['h', '高']
      ];
      for (var i = 0; i < defs.length; i++)
        (function (key, label) {
          var lb = document.createElement('span');
          lb.className = 'dshwv-felab';
          lb.style.flex = '0 0 auto';
          lb.textContent = label;
          rowA.appendChild(lb);
          var inp = document.createElement('input');
          inp.type = 'number';
          inp.className = 'dshwv-fenum';
          inp.step = '1';
          inp.style.flex = '1 1 52px';
          inp.style.width = 'auto';
          inp.style.minWidth = '48px';
          inp.title = '内容显示范围（画布单位 0–1026 / 0–700）；方向键 1、Shift 10、Alt 0.2';
          inp.addEventListener('input', function () {
            var s = frameNormSafe(frameEditDraft.safe);
            s[key] = frameClampNum(
              Number(inp.value),
              key === 'w' || key === 'h' ? 40 : 0,
              key === 'w' ? FRAME_W : key === 'h' ? FRAME_H : FRAME_W
            );
            frameEditSetSafe(s);
          });
          inp.addEventListener('keydown', function (e) {
            frameEditSafeKey(e, key);
          });
          rowA.appendChild(inp);
          fields[key] = inp;
        })(defs[i][0], defs[i][1]);
      e.body.appendChild(rowA);
      var rowB = document.createElement('div');
      rowB.className = 'dshwv-ferow';
      rowB.style.width = '100%';
      var mlb = document.createElement('span');
      mlb.className = 'dshwv-felab';
      mlb.style.flex = '0 0 auto';
      mlb.textContent = '位移';
      rowB.appendChild(mlb);
      var mFields = {};
      var mDefs = [
        ['x', 'x'],
        ['y', 'y']
      ];
      for (var k2 = 0; k2 < mDefs.length; k2++)
        (function (key, label) {
          var lb2 = document.createElement('span');
          lb2.className = 'dshwv-felab';
          lb2.style.flex = '0 0 auto';
          lb2.textContent = label;
          rowB.appendChild(lb2);
          var inp2 = document.createElement('input');
          inp2.type = 'number';
          inp2.className = 'dshwv-fenum';
          inp2.step = '1';
          inp2.style.flex = '1 1 52px';
          inp2.style.width = 'auto';
          inp2.style.minWidth = '48px';
          inp2.title = '位移（画布单位，也可以直接拖预览里的泡泡）';
          inp2.addEventListener('input', function () {
            frameEditSetOffset(key, Number(inp2.value));
          });
          rowB.appendChild(inp2);
          mFields[key] = inp2;
        })(mDefs[k2][0], mDefs[k2][1]);
      e.body.appendChild(rowB);
      frameEditSafeFields = fields;
      frameEditMoveFields = mFields;
      frameEditSafeFieldsRefresh();
      frameEditMoveFieldsRefresh();
    } catch (err) {}
  }
  function frameEditMoveFieldsRefresh() {
    try {
      if (!frameEditMoveFields || !frameEditDraft) return;
      var kinds = frameEditTargets();
      function commonNum(key) {
        var has = false,
          same = true,
          val = 0;
        for (var i = 0; i < kinds.length; i++) {
          var sl = frameEditSlotOf(kinds[i]);
          if (!sl) continue;
          var v = Number(sl[key]) || 0;
          if (!has) {
            val = v;
            has = true;
          } else if (v !== val) same = false;
        }
        return {
          same: same,
          val: val
        };
      }
      var cx = commonNum('dx');
      var cy = commonNum('dy');
      if (frameEditMoveFields.x) {
        frameEditMoveFields.x.value = cx.same ? String(frameR2(cx.val)) : '';
        frameEditMoveFields.x.placeholder = cx.same ? '' : '多个';
      }
      if (frameEditMoveFields.y) {
        frameEditMoveFields.y.value = cy.same ? String(frameR2(cy.val)) : '';
        frameEditMoveFields.y.placeholder = cy.same ? '' : '多个';
      }
    } catch (err) {}
  }
  function frameEditSafeFieldsRefresh() {
    try {
      if (!frameEditSafeFields || !frameEditDraft || !frameEditSafeFields.x) return;
      var s = frameNormSafe(frameEditDraft.safe);
      if (document.activeElement !== frameEditSafeFields.x) frameEditSafeFields.x.value = String(frameR2(s.x));
      if (document.activeElement !== frameEditSafeFields.y) frameEditSafeFields.y.value = String(frameR2(s.y));
      if (document.activeElement !== frameEditSafeFields.w) frameEditSafeFields.w.value = String(frameR2(s.w));
      if (document.activeElement !== frameEditSafeFields.h) frameEditSafeFields.h.value = String(frameR2(s.h));
    } catch (err) {}
  }
  function frameEditFieldsRefresh() {
    try {
      if (!frameEditFields || !frameEditDraft) return;
      var kinds = frameEditTargets();
      function commonNum(key) {
        var has = false,
          same = true,
          val = null;
        for (var i = 0; i < kinds.length; i++) {
          var sl = frameEditSlotOf(kinds[i]);
          if (!sl) continue;
          var v = Number(sl[key]) || 0;
          if (!has) {
            val = v;
            has = true;
          } else if (v !== val) same = false;
        }
        return {
          same: same,
          val: val
        };
      }
      var cx = commonNum('dx'),
        cy = commonNum('dy');
      if (frameEditFields.x) {
        frameEditFields.x.value = cx.same ? String(frameR2(cx.val || 0)) : '';
        frameEditFields.x.placeholder = cx.same ? '' : '多个';
      }
      if (frameEditFields.y) {
        frameEditFields.y.value = cy.same ? String(frameR2(cy.val || 0)) : '';
        frameEditFields.y.placeholder = cy.same ? '' : '多个';
      }
      var sl0 = frameEditSlotOf(kinds[0]);
      var sc = sl0 && isFinite(sl0.scale) ? Number(sl0.scale) : 1;
      if (frameEditFields.scRange) frameEditFields.scRange.value = String(sc);
      if (frameEditFields.scNum && document.activeElement !== frameEditFields.scNum)
        frameEditFields.scNum.value = String(frameR2(sc));
    } catch (err) {}
  }
  function frameEditTitleBuild() {
    try {
      if (!frameEditTitleEl) return;
      frameEditTitleEl.innerHTML = '';
      var t = document.createElement('span');
      if (frameEditMode === 'edit')
        t.textContent = '编辑泡泡框：' + String((frameEditDraft && frameEditDraft.name) || '');
      else if (frameEditMode === 'saveas') t.textContent = '另存为泡泡框';
      else t.textContent = '新建泡泡框';
      frameEditTitleEl.appendChild(t);
      frameEditTitleEl.appendChild(
        dshwvAskDot(
          '<div class="dshwv-help-title">泡泡框编辑器</div><div>· 预览里<b>拖动</b>任一泡泡可移动（钳制在画布内、至少 30% 可见）</div><div>· 左侧选<b>大泡泡/小泡泡1/小泡泡2/全选</b>，右侧改属性</div><div>· 小泡泡只能删（隐藏）不能加；大泡泡不可删</div><div>· 三个内置预设：经典椭圆 / 圆角矩形 / 方形锯齿；也可写自定义 SVG 代码</div><div>· 「取消」不会改动任何东西；「重置」回到<b>打开这个窗口时</b>的样子</div><div>· <b>内容限制范围</b>：文字只会落在这个矩形里（只管大泡泡）。预览里拖它的<b>边框</b>可移动、拖 8 个方块可缩放；方向键 1 / Shift 10 / Alt 0.2；靠近中线·边缘·其它泡泡时吸附（6）</div><div>· 「自动估算」按当前形状找一块尽量大的干净区域；失败或用不上时回落默认（也能当"重置"用）</div><div>· SVG 代码：留空用上面选的预设，填了按代码画（按 1026×700 画布坐标）；只放行 path/ellipse/circle/rect/polygon/polyline/g 与几何·描边属性，脚本/事件/外链会被剥掉</div><div>· 图片：走站内图库；"上传新图"保持原比例（GIF 也能用），"裁剪…"复用角色导入的裁剪窗口</div><div>· 预览用的是你「首次点击」的真实内容；虚线框 = 当前选中的槽位</div><div class="dshwv-help-note">保存进框库后，还要在「自定义泡泡」窗口点<b>保存</b>才会落盘生效。</div>'
        )
      );
    } catch (err) {}
  }
  function frameEditBtnsBuild() {
    try {
      if (!frameEditBtnsEl) return;
      frameEditBtnsEl.innerHTML = '';
      function btn(label, cls, fn) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'dshwv-bubbtn ' + cls;
        b.textContent = label;
        b.addEventListener('click', function (e) {
          try {
            e.stopPropagation();
          } catch (err) {}
          try {
            fn();
          } catch (err) {}
        });
        frameEditBtnsEl.appendChild(b);
        return b;
      }
      btn('取消', 'dshwv-bubbtn-no', function () {
        if (frameEditIsDirty())
          showConfirm('放弃这个泡泡框的未保存修改?', function () {
            frameEditClose();
          });
        else frameEditClose();
      });
      btn('重置', 'dshwv-bubbtn-no', function () {
        if (!frameEditSnap) return;
        frameEditDraft = JSON.parse(frameEditSnap);
        frameEditSel = 'big';
        if (frameEditNameInp) frameEditNameInp.value = String(frameEditDraft.name || '');
        frameEditTitleBuild();
        frameEditSlotsRefresh();
        frameEditAttrsBuild();
        frameEditPreviewRefresh();
      });
      if (frameEditMode === 'edit')
        btn('另存为并应用', 'dshwv-bubbtn-no', function () {
          frameEditCommit('saveas');
        });
      if (frameEditMode === 'edit')
        btn('保存并应用', 'dshwv-bubbtn-ok', function () {
          frameEditCommit('save');
        });
      else
        btn(frameEditMode === 'new' ? '存为新样式并应用' : '另存为并应用', 'dshwv-bubbtn-ok', function () {
          frameEditCommit(frameEditMode === 'new' ? 'new' : 'saveas');
        });
    } catch (err) {}
  }
  function frameEditClose() {
    try {
      if (frameEditMask) hideEditor(frameEditMask);
    } catch (err) {}
    frameEditDrag = null;
  }
  function frameEditCopyName(name) {
    try {
      var base = String(name || '泡泡框');
      var used = framesNow().frames.some(function (x) {
        return x.name === base;
      });
      if (!used) return base.slice(0, 24);
      return (base + ' 副本').slice(0, 24);
    } catch (err) {
      return String(name || '泡泡框').slice(0, 24);
    }
  }
  function openFrameEditor(mode, frameId) {
    try {
      whaleZClean();
      frameEditMode = mode === 'edit' || mode === 'saveas' ? mode : 'new';
      var list = framesNow();
      var base = null;
      if (frameEditMode === 'new') {
        var seed = frameBuiltin();
        base = frameNormOne(JSON.parse(JSON.stringify(seed)), list.frames.length);
        base.id = '';
        base.builtin = false;
        base.pinned = 0;
        base.createdAt = Date.now();
        base.name = (
          '泡泡框' +
          (list.frames.filter(function (x) {
            return !x.builtin;
          }).length +
            1)
        ).slice(0, 24);
        base.slots.big.svgPreset = 'classic';
        base.safe = frameLegacySafe();
        frameEditOrig = null;
      } else {
        var src = frameById(frameId);
        if (!src) {
          dshwvToast('这个泡泡框已经不存在了', 'no');
          return;
        }
        if (src.builtin) {
          dshwvToast('内置框只读：请先「复制」或「另存为」', 'no');
          return;
        }
        base = frameNormOne(JSON.parse(JSON.stringify(src)), 0);
        frameEditOrig = JSON.parse(JSON.stringify(base));
        if (frameEditMode === 'saveas') {
          base.id = '';
          base.pinned = 0;
          base.createdAt = Date.now();
          base.name = frameEditCopyName(base.name);
        }
      }
      frameEditDraft = base;
      frameEditSnap = JSON.stringify(base);
      frameEditSel = 'big';
      frameEditDrag = null;
      if (frameEditNameInp) frameEditNameInp.value = String(base.name || '');
      frameEditTitleBuild();
      frameEditSlotsRefresh();
      frameEditAttrsBuild();
      frameEditBtnsBuild();
      showEditor(frameEditMask);
      dshwLayerUp(frameEditMask, 20500);
      try {
        frameLibToggle(false);
      } catch (err) {}
      frameEditPreviewRefresh();
      frameEditOpaqueWarmup(null);
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      try {
        dshwvToast('打开泡泡框编辑器失败（已跳过，其他功能不受影响）', 'no');
      } catch (e2) {}
    }
  }
  function frameEditCommit(kind) {
    try {
      if (!frameEditDraft) return;
      var list = framesNow();
      var draft = frameNormOne(JSON.parse(JSON.stringify(frameEditDraft)), list.frames.length);
      draft.builtin = false;
      var frames = list.frames.slice();
      var saved = null;
      var addNew = kind !== 'save' || frameEditMode !== 'edit' || !frameEditOrig;
      if (addNew) {
        draft.id = 'frame_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
        draft.createdAt = Date.now();
        draft.pinned = 0;
        if (frameEditMode === 'saveas' || kind === 'saveas') draft.name = frameEditCopyName(draft.name);
        frames.push(draft);
        saved = draft;
      } else {
        draft.id = String(frameEditOrig.id);
        draft.createdAt = Number(frameEditOrig.createdAt) || Date.now();
        draft.pinned = Number(frameEditOrig.pinned) || 0;
        var replaced = false;
        frames = frames.map(function (x) {
          if (x.id === draft.id) {
            replaced = true;
            return draft;
          }
          return x;
        });
        if (!replaced) frames.push(draft);
        saved = draft;
      }
      var applyNow = true;
      var nextDefault = list.defaultFrameId;
      if (applyNow && saved && kind !== 'save') nextDefault = saved.id;
      if (applyNow && saved && frameEditMode === 'new') nextDefault = saved.id;
      var sorted = framesNorm(frames, nextDefault);
      bubbleFrames = sorted;
      frameEditClose();
      frameInvalidateApplied();
      frameLibRefresh();
      frameLibBuild();
      frameReapplyCurrent();
      try {
        if (typeof renderBubbleEditor === 'function' && bubbleMask && editorOpen(bubbleMask))
          renderBubbleEditor();
      } catch (err) {}
      try {
        var nm = frameEsc(saved.name);
        var asDefault = kind !== 'save';
        dshwvToast(
          kind === 'save'
            ? '已更新并应用泡泡框「' + nm + '」'
            : '已保存并应用「' + nm + '」' + (asDefault ? '（已设为保底框）' : ''),
          'ok',
          2600
        );
      } catch (err) {}
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      try {
        dshwvToast('泡泡框保存失败，请重试', 'no');
      } catch (e2) {}
    }
  }
  try {
    frameEditMask = document.createElement('div');
    frameEditMask.className = 'dshwv-framemask';
    frameEditMask.style.display = 'none';
    frameEditCard = document.createElement('div');
    frameEditCard.className = 'dshwv-framecard';
    frameEditTitleEl = document.createElement('div');
    frameEditTitleEl.className = 'dshwv-fetitle';
    frameEditCard.appendChild(frameEditTitleEl);
    var frameEditNameRow = document.createElement('div');
    frameEditNameRow.className = 'dshwv-fename';
    frameEditNameRow.style.cssText =
      'justify-content:center;border-bottom:1px solid rgba(108,73,63,.12);margin:6px 0 0;padding-bottom:6px';
    frameEditNameInp = document.createElement('input');
    frameEditNameInp.type = 'text';
    frameEditNameInp.className = 'dshwv-feinp';
    frameEditNameInp.style.cssText = 'flex:0 0 auto;width:200px;max-width:62%;text-align:center';
    frameEditNameInp.maxLength = 24;
    frameEditNameInp.placeholder = '泡泡框名（最多 24 字）';
    frameEditNameInp.addEventListener('input', function () {
      try {
        frameEditDraft.name = String(frameEditNameInp.value || '').slice(0, 24);
      } catch (err) {}
    });
    frameEditNameRow.appendChild(frameEditNameInp);
    frameEditStageBox = document.createElement('div');
    frameEditStageBox.className = 'dshwv-festagebox';
    frameEditCard.appendChild(frameEditStageBox);
    frameEditCard.appendChild(frameEditNameRow);
    var frameEditBody = document.createElement('div');
    frameEditBody.className = 'dshwv-febody';
    frameEditSlotsEl = document.createElement('div');
    frameEditSlotsEl.className = 'dshwv-feslots';
    frameEditBody.appendChild(frameEditSlotsEl);
    frameEditAttrsEl = document.createElement('div');
    frameEditAttrsEl.className = 'dshwv-feattrs';
    frameEditBody.appendChild(frameEditAttrsEl);
    frameEditCard.appendChild(frameEditBody);
    frameEditBtnsEl = document.createElement('div');
    frameEditBtnsEl.className = 'dshwv-febtns';
    frameEditCard.appendChild(frameEditBtnsEl);
    frameEditMask.appendChild(frameEditCard);
    dshwBodyAppend(frameEditMask);
    lifetime.listen(document, 'pointermove', frameEditStageMove, true);
    lifetime.listen(document, 'pointerup', frameEditStageUp, true);
    lifetime.listen(document, 'pointercancel', frameEditStageUp, true);
    lifetime.listen(window, 'resize', function () {
      try {
        if (frameEditMask && editorOpen(frameEditMask)) frameEditPreviewRefresh();
      } catch (err) {}
    });
  } catch (err) {}
  function bubbleCloneModule(m) {
    return JSON.parse(JSON.stringify(m || {}));
  }
  function bubbleLibAdd(name, module) {
    try {
      if (!module) return null;
      var id = 'bmod_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
      var it = {
        id: id,
        name:
          String(name || '')
            .trim()
            .slice(0, 20) || '模块' + (bubbleLib.length + 1),
        module: bubbleCloneModule(module)
      };
      bubbleLib.push(it);
      return it;
    } catch (err) {
      return null;
    }
  }
  function bubbleLibDel(id) {
    bubbleLib = bubbleLib.filter(function (x) {
      return x.id !== id;
    });
  }
  function applyBubbleCfgSeq() {
    try {
      if (!bubbleCfg || !Array.isArray(bubbleCfg.items) || !bubbleCfg.items.length) return;
      try {
        syncFramesFromCfg();
      } catch (err) {}
      var seq = [];
      for (var i = 0; i < bubbleCfg.items.length; i++) {
        var it = bubbleCfg.items[i];
        var itFrame = {};
        try {
          if (it && typeof it.frameId === 'string' && it.frameId) itFrame.frameId = it.frameId;
          if (it && it.frameOverride && typeof it.frameOverride === 'object') itFrame.frameOverride = it.frameOverride;
        } catch (err) {}
        if (it && it.kind === 'choice' && Array.isArray(it.options)) {
          var opts = [];
          for (var ci = 0; ci < it.options.length && ci < 2; ci++) {
            var co = it.options[ci] || {};
            var cit = co.item || {};
            var citem = null;
            if (cit.kind === 'custom' && Array.isArray(cit.modules))
              citem = {
                kind: 'custom',
                modules: cit.modules
              };
            else if (cit.kind === 'random')
              citem = {
                kind: 'random'
              };
            else
              citem = {
                kind: 'normal'
              };
            var sideFrame = {};
            try {
              if (co && typeof co.frameId === 'string' && co.frameId) sideFrame.frameId = co.frameId;
              if (co && co.frameOverride && typeof co.frameOverride === 'object')
                sideFrame.frameOverride = co.frameOverride;
              if (cit && typeof cit.frameId === 'string' && cit.frameId) sideFrame.frameId = cit.frameId;
              if (cit && cit.frameOverride && typeof cit.frameOverride === 'object')
                sideFrame.frameOverride = cit.frameOverride;
            } catch (err) {}
            opts.push(
              Object.assign(
                {
                  w: bubbleChoiceWeight(co),
                  item: Object.assign({}, citem, sideFrame)
                },
                sideFrame
              )
            );
          }
          if (opts.length) {
            seq.push(
              Object.assign(
                {
                  kind: 'choice',
                  options: opts
                },
                itFrame
              )
            );
            continue;
          }
        }
        if (it && it.kind === 'custom' && Array.isArray(it.modules))
          seq.push(
            Object.assign(
              {
                kind: 'custom',
                modules: it.modules
              },
              itFrame
            )
          );
        else if (it && it.kind === 'random')
          seq.push(
            Object.assign(
              {
                kind: 'random'
              },
              itFrame
            )
          );
        else
          seq.push(
            Object.assign(
              {
                kind: 'normal'
              },
              itFrame
            )
          );
      }
      if (seq.length) bubbleSeq = seq;
    } catch (err) {}
  }
  async function loadBubbleCfg() {
    try {
      const {config} = await petRequest(BUBBLE_URL);
      bubbleCfg = config ? restoreImportedBubbleQueue(config) : null;
      bubbleLib = bubbleCfg?.lib ? structuredClone(bubbleCfg.lib) : [];
      bubbleTapAdvance = config?.tapAdvance === true;
      if (bubbleCfg) applyBubbleCfgSeq();
      return true;
    } catch (error) {
      // An unreadable saved configuration must never open an editor seeded with defaults.
      void reportDiagnostic('ui.request_failed', error);
      return false;
    }
  }
  function saveBubbleCfg(cfg, okFn) {
    try {
      petRequest(BUBBLE_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(cfg)
      })
        .then(function (d) {
          if (d && d.ok && d.config) {
            bubbleCfg = restoreImportedBubbleQueue(d.config);
            applyBubbleCfgSeq();
            if (okFn) okFn();
          } else if (okFn) okFn(false);
        })
        .catch(function () {
          if (okFn) okFn(false);
        });
    } catch (err) {
      if (okFn) okFn(false);
    }
  }
  function bubbleRowKeyOf(m) {
    try {
      m = m || {};
      var n = m.row;
      if (typeof n === 'number' && isFinite(n) && Math.round(n) === n && n > 0) return n;
    } catch (err) {}
    return null;
  }
  function bubbleIsImgMod(m) {
    return !!m && (m.type === 'image' || m.type === 'randimg');
  }
  function bubbleRowsOf(mods) {
    var out = [];
    if (!Array.isArray(mods)) return out;
    var cur = null;
    for (var i = 0; i < mods.length; i++) {
      var m = mods[i] || {};
      if (bubbleIsImgMod(m)) {
        out.push([m]);
        cur = null;
        continue;
      }
      if (cur && cur.key !== null && bubbleRowKeyOf(m) === cur.key) {
        cur.row.push(m);
        continue;
      }
      cur = {
        key: bubbleRowKeyOf(m),
        row: [m]
      };
      out.push(cur.row);
    }
    return out;
  }
  function bubbleRowsFlat(rows) {
    var flat = [];
    try {
      if (!Array.isArray(rows)) return flat;
      for (var r = 0; r < rows.length; r++) {
        var row = rows[r];
        if (!row || !row.length) continue;
        var multi = row.length > 1;
        for (var i = 0; i < row.length; i++) {
          var m = row[i];
          if (!m || typeof m !== 'object') continue;
          if (multi) m.row = r + 1;
          else
            try {
              delete m.row;
            } catch (err) {}
          flat.push(m);
        }
      }
    } catch (err) {}
    return flat;
  }
  function bubbleRowsCanon(mods) {
    try {
      if (!Array.isArray(mods)) return;
      var flat = bubbleRowsFlat(bubbleRowsOf(mods));
      mods.length = 0;
      for (var i = 0; i < flat.length; i++) mods.push(flat[i]);
    } catch (err) {}
  }
  function bubbleClearAll() {
    try {
      if (bubbleTtlTimer) {
        clearTimeout(bubbleTtlTimer);
        bubbleTtlTimer = null;
      }
    } catch (err) {}
    try {
      if (bubbleTimer) {
        clearTimeout(bubbleTimer);
        bubbleTimer = null;
      }
    } catch (err) {}
    try {
      if (bubbleSwapTimer) {
        clearTimeout(bubbleSwapTimer);
        bubbleSwapTimer = null;
      }
    } catch (err) {}
    try {
      if (hintFadeTimer) {
        clearTimeout(hintFadeTimer);
        hintFadeTimer = null;
      }
    } catch (err) {}
    try {
      if (gifFadeTimer) {
        clearTimeout(gifFadeTimer);
        gifFadeTimer = null;
      }
    } catch (err) {}
    try {
      if (costBubbleTimer) {
        clearTimeout(costBubbleTimer);
        costBubbleTimer = null;
      }
    } catch (err) {}
    try {
      if (animId) {
        cancelAnimationFrame(animId);
        animId = null;
      }
    } catch (err) {}
    try {
      if (animDelayTimer) {
        clearTimeout(animDelayTimer);
        animDelayTimer = null;
      }
    } catch (err) {}
    try {
      if (settleTimer) {
        clearTimeout(settleTimer);
        settleTimer = null;
      }
    } catch (err) {}
  }
  function bubbleCloseVisual() {
    bubbleTtlClear();
    try {
      bubbleBox.classList.remove('dshwv-pop-open');
    } catch (err) {}
    try {
      textBox.style.transition = '';
      textBox.style.opacity = '';
    } catch (err) {}
    try {
      hintEl.style.transition = '';
      hintEl.style.opacity = '';
    } catch (err) {}
    try {
      if (gifFadeTimer) {
        clearTimeout(gifFadeTimer);
        gifFadeTimer = null;
      }
    } catch (err) {}
    gifFadeTimer = setTimeout(function () {
      gifFadeTimer = null;
      try {
        gifEl.style.display = 'none';
      } catch (err) {}
    }, 240);
  }
  function bubbleClearModuleRows() {
    try {
      var els = textBox.querySelectorAll('.dshwv-trow, .dshwv-mimg');
      for (var i = 0; i < els.length; i++)
        try {
          textBox.removeChild(els[i]);
        } catch (err) {}
    } catch (err) {}
  }
  function sceneOpen(kind, renderFn, ttlMs) {
    var wasOpen = bubbleShown;
    bubbleClearAll();
    bubbleClearModuleRows();
    try {
      gifEl.style.display = 'none';
      gifEl.style.opacity = '';
    } catch (err) {}
    try {
      textBox.style.transition = '';
      textBox.style.opacity = '';
    } catch (err) {}
    bubbleScene = {
      kind: kind,
      ttlMs: ttlMs || 0
    };
    bubbleShown = true;
    function finish() {
      try {
        renderFn();
      } catch (err) {}
      try {
        bubbleBox.classList.add('dshwv-pop-open');
      } catch (err) {}
      if (wasOpen)
        try {
          textBox.style.transition = 'opacity .16s ease';
          textBox.style.opacity = '1';
          bubbleSwapTimer = setTimeout(function () {
            bubbleSwapTimer = null;
            try {
              textBox.style.transition = '';
              textBox.style.opacity = '';
            } catch (err) {}
          }, 180);
        } catch (err) {}
      if (ttlMs > 0) {
        bubbleTtlArmed(ttlMs);
        bubbleTtlTimer = setTimeout(bubbleAutoClose, ttlMs);
      } else bubbleTtlClear();
    }
    if (wasOpen)
      try {
        textBox.style.transition = 'opacity .12s ease';
        textBox.style.opacity = '0';
        bubbleSwapTimer = setTimeout(function () {
          bubbleSwapTimer = null;
          finish();
        }, 120);
      } catch (err) {
        finish();
      }
    else finish();
  }
  function bubbleAutoClose() {
    bubbleTtlTimer = null;
    bubbleTtlClear();
    hideBubble();
  }
  function bubbleRenderDefault() {
    restoreBubbleLines();
  }
  function bubbleRenderRandom(lines) {
    if (lines && lines.gif)
      if (gifFailed)
        lines = singleCenter(
          'A',
          pickOne(['gif 加载失败了...', '今天没有动图给你看~', '呜呜 动图不见了...']),
          '',
          true
        );
      else {
        try {
          gifEl.style.display = 'block';
          gifEl.style.opacity = '';
        } catch (err) {}
        labelEl.style.display = 'none';
        amountEl.style.display = 'none';
        hintEl.style.display = 'none';
        return;
      }
    applyBubbleLines(lines);
  }
  function bubblePickChoiceStep(step) {
    var opts = bubbleChoiceOptions(step);
    if (!opts.length) return null;
    var total = 0;
    for (var i = 0; i < opts.length; i++) total += bubbleChoiceWeight(opts[i]);
    var r = Math.random() * total;
    var acc = 0;
    for (var j = 0; j < opts.length; j++) {
      acc += bubbleChoiceWeight(opts[j]);
      if (r < acc) return (opts[j] && opts[j].item) || null;
    }
    var last = opts[opts.length - 1];
    return (last && last.item) || null;
  }
  function bubbleShowSeqNext() {
    if (bubbleSeqIdx === 0) {
      bubbleSeqIdx = 1;
      applyBubbleFrameFor(bubbleSeq[0] || null);
      sceneOpen(
        'clock',
        function () {
          labelEl.style.display = 'none';
          amountEl.style.display = 'none';
          hintEl.style.display = 'none';
          textBox.appendChild(timelineClockView);
          drawTimelineClock();
          onClockOpen?.();
        },
        0
      );
      return;
    }
    timelineClockView.remove();
    var step = bubbleSeq[bubbleSeqIdx];
    if (!step) {
      hideBubble();
      return;
    }
    bubbleSeqIdx++;
    var item = bubbleIsChoice(step) ? bubblePickChoiceStep(step) : step;
    if (!item) {
      hideBubble();
      return;
    }
    try {
      var frameCtx = item;
      if (step !== item && !item.frameId && step.frameId)
        frameCtx = {
          frameId: step.frameId,
          frameOverride: item.frameOverride || step.frameOverride
        };
      applyBubbleFrameFor(frameCtx);
    } catch (err) {}
    if (item.kind === 'random') {
      var lines = pickRandomLines();
      sceneOpen(
        'random',
        function () {
          bubbleRenderRandom(lines);
        },
        BUBBLE_MS
      );
    } else if (item.kind === 'custom')
      sceneOpen(
        'custom',
        function () {
          bubbleRenderModules(item.modules || []);
        },
        BUBBLE_MS
      );
    else sceneOpen('normal', bubbleRenderDefault, BUBBLE_MS);
  }
  function bubbleModuleFontU(level) {
    var n = Number(level) || 6;
    n = Math.max(1, Math.min(50, Math.round(n)));
    return Math.round(40 + (200 * (n - 1)) / 49);
  }
  var dshwvTplHelpEl = null;
  var dshwvHintEl = null;
  var dshwvHintPinned = false;
  var dshwvHintShownAt = 0;
  function dshwvHintHide() {
    dshwvHintPinned = false;
    if (dshwvHintEl) dshwvHintEl.style.display = 'none';
  }
  function dshwvHintEnsure() {
    if (dshwvHintEl) return dshwvHintEl;
    dshwvHintEl = document.createElement('div');
    dshwvHintEl.className = 'dshwv-tplhelp dshwv-hintbox';
    dshwvHintEl.style.display = 'none';
    dshwBodyAppend(dshwvHintEl);
    lifetime.listen(document, 
      'pointerdown',
      function (e) {
        if (!dshwvHintEl || dshwvHintEl.style.display === 'none') return;
        try {
          if (e.target && e.target.closest && (e.target.closest('.dshwv-askq') || e.target.closest('.dshwv-hintbox')))
            return;
        } catch (err) {}
        dshwvHintHide();
      },
      true
    );
    lifetime.listen(document, 'keydown', function (e) {
      if (dshwvComposingNow()) return;
      if (e.key === 'Escape') dshwvHintHide();
    });
    return dshwvHintEl;
  }
  function dshwvHintShow(html, anchor, pinned) {
    var el = dshwvHintEnsure();
    try {
      if (dshwvTplHelpEl) dshwvTplHelpEl.style.display = 'none';
    } catch (err) {}
    el.innerHTML = html;
    el.style.display = 'block';
    try {
      el.style.zIndex = String(Math.max(26080, Math.round(visibleTopZ()) + 10));
    } catch (err) {}
    dshwvHintPinned = !!pinned;
    dshwvHintShownAt = Date.now();
    try {
      var r = anchor
        ? anchor.getBoundingClientRect()
        : {
            left: 60,
            top: 120,
            right: 180,
            bottom: 140
          };
      var vp = viewport();
      var w = el.offsetWidth || 320;
      var h = el.offsetHeight || 120;
      var left = Math.max(4, Math.min(r.left, vp.w - w - 4));
      var top = r.bottom + 6;
      if (top + h > vp.h - 4) top = Math.max(4, r.top - h - 6);
      el.style.left = Math.round(left) + 'px';
      el.style.top = Math.round(top) + 'px';
    } catch (err) {}
  }
  function dshwvAskDot(html) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'dshwv-askq dshwv-tplq';
    b.textContent = '?';
    b.title = '查看说明';
    b.addEventListener('mouseenter', function () {
      if (dshwvHintPinned && dshwvHintEl && dshwvHintEl.style.display === 'block') return;
      dshwvHintShow(html, b, false);
    });
    b.addEventListener('mouseleave', function () {
      if (!dshwvHintPinned) dshwvHintHide();
    });
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      if (
        dshwvHintEl &&
        dshwvHintEl.style.display === 'block' &&
        dshwvHintPinned &&
        Date.now() - dshwvHintShownAt > 350
      ) {
        dshwvHintHide();
        return;
      }
      dshwvHintShow(html, b, true);
    });
    return b;
  }
  function bubbleMarqueeDur() {
    return Math.round(1500 + Math.random() * 3e3) + 'ms';
  }
  function bubblePickLine(lines, avoidIdx) {
    if (!Array.isArray(lines) || !lines.length) return null;
    if (lines.length === 1) return 0;
    var total = 0;
    for (var i = 0; i < lines.length; i++) total += Math.max(1, Number(lines[i].w) || 1);
    var pick;
    for (var guard = 0; guard < 6; guard++) {
      var r = Math.random() * total;
      var acc = 0;
      pick = lines.length - 1;
      for (var j = 0; j < lines.length; j++) {
        acc += Math.max(1, Number(lines[j].w) || 1);
        if (r < acc) {
          pick = j;
          break;
        }
      }
      if (pick !== avoidIdx) break;
    }
    return pick;
  }
  function bubbleRgbSchemeOk(s) {
    return (
      s === 'candy' ||
      s === 'rouge' ||
      s === 'bamboo' ||
      s === 'aurora' ||
      s === 'deepsea' ||
      s === 'sunset' ||
      s === 'forest' ||
      s === 'champagne' ||
      s === 'lavender' ||
      s === 'mint' ||
      s === 'lava' ||
      s === 'galaxy' ||
      s === 'ink' ||
      s === 'indigo' ||
      s === 'blaze' ||
      s === 'amber'
    );
  }
  function bubbleRowContentOf(mod) {
    mod = mod || {};
    if (mod.type === 'random' && Array.isArray(mod.lines)) {
      var pi = bubblePickLine(mod.lines, mod._lastPick);
      if (pi !== null && pi !== void 0 && mod.lines[pi]) {
        mod._lastPick = pi;
        return {
          txt: mod.lines[pi].t,
          line: mod.lines[pi]
        };
      }
      return {
        txt: '',
        line: null
      };
    }
    return {
      txt: mod.text || '',
      line: null
    };
  }
  function bubbleRowsTo(parentEl, mods) {
    if (!parentEl || !Array.isArray(mods)) return;
    var old = parentEl.querySelectorAll('.dshwv-trow, .dshwv-mimg');
    for (var i = 0; i < old.length; i++)
      try {
        parentEl.removeChild(old[i]);
      } catch (err) {}
    var ROW_MAX = 6;
    var MOD_MAX = 6;
    function blockOf(m, rowContent) {
      var line = rowContent ? rowContent.line : null;
      var fSize = m.size;
      var fColor = m.color;
      var fBold = m.bold;
      var fItalic = m.italic;
      var fUl = m.ul;
      var fRgb = m.rgb;
      if (line) {
        if (line.size) fSize = line.size;
        if (line.color) fColor = line.color;
        if (line.bold === false) fBold = false;
        else if (line.bold === true) fBold = true;
        if (line.italic === false) fItalic = false;
        else if (line.italic === true) fItalic = true;
        if (line.ul === false) fUl = false;
        else if (line.ul === true) fUl = true;
        if (line.rgb) fRgb = line.rgb;
      }
      if (m.type === 'random' && fBold !== false) fBold = true;
      var curPeak = false;
      var effBg = '';
      var effBgRgb = '';
      if (false) {
        effBgRgb = curPeak ? String(m.peakBgRgb || '') : String(m.offBgRgb || '');
        effBg = effBgRgb ? '' : curPeak ? String(m.peakBg || '') : String(m.offBg || '');
      } else {
        if (line && line.bgRgb) effBgRgb = String(line.bgRgb);
        else if (line && line.bg) effBg = String(line.bg);
        if (!effBgRgb && !effBg)
          if (m.bgRgb) effBgRgb = String(m.bgRgb);
          else if (m.bg) effBg = String(m.bg);
      }
      if (effBgRgb === 'true') effBgRgb = 'macaron';
      var needBg = !!(effBgRgb || effBg);
      var row = document.createElement('div');
      row.className = 'dshwv-trow';
      var tx = row;
      if (needBg) {
        row.style.padding = '1px 6px';
        row.style.borderRadius = '7px';
        row.style.textShadow = 'none';
        tx = document.createElement('span');
        tx.className = 'dshwv-trowtx';
        row.appendChild(tx);
      }
      tx.textContent = String(rowContent.txt);
      if (false) {
        row.style.whiteSpace = 'nowrap';
        row.style.maxWidth = 'none';
      }
      row.style.fontSize = 'calc(var(--dshw-u) * ' + bubbleModuleFontU(fSize) + ')';
      if (fBold) row.style.fontWeight = false ? '900' : '700';
      else if (false) row.style.fontWeight = '800';
      if (fItalic) row.style.fontStyle = 'italic';
      if (fUl) row.style.textDecoration = 'underline';
      var fFont = m.fontFamily || '';
      if (line && line.fontFamily) fFont = line.fontFamily;
      if (fFont) row.style.fontFamily = fFont;
      if (false) row.style.fontVariantNumeric = 'tabular-nums';
      var marquee = fRgb;
      if (false) {
        var peakStateMarquee = curPeak ? m.peakRgb || '' : m.offRgb || '';
        if (peakStateMarquee) marquee = peakStateMarquee;
      }
      function applyTextGradient(target, g) {
        target.classList.add('dshwv-rgb');
        var scheme = g === true ? 'macaron' : String(g || 'macaron');
        if (bubbleRgbSchemeOk(scheme)) target.classList.add('dshwv-rgb-' + scheme);
      }
      if (marquee) {
        var mt = needBg ? tx : row;
        applyTextGradient(mt, marquee);
        mt.style.animationDuration = bubbleMarqueeDur();
      } else if (false) {
        var pcol = curPeak ? m.peakColor || '' : m.offColor || '';
        if (pcol) row.style.color = pcol;
        else if (fColor) row.style.color = fColor;
      } else if (fColor) row.style.color = fColor;
      if (needBg)
        if (effBgRgb) {
          row.classList.add('dshwv-bgrgb');
          if (bubbleRgbSchemeOk(effBgRgb) || effBgRgb === 'macaron') row.classList.add('dshwv-bgrgb-' + effBgRgb);
          row.style.animationDuration = bubbleMarqueeDur();
        } else if (effBg) row.style.background = effBg;
      return {
        el: row,
        tx: tx,
        fSize: fSize,
        mod: m,
        peak: false,
        bg: needBg,
        curPeak: curPeak
      };
    }
    function maybeWrap(blk) {
      if (!blk || blk.peak) return;
      try {
        var compFs = window.getComputedStyle ? parseFloat(window.getComputedStyle(blk.el).fontSize) : 0;
        var multNow = bubbleModuleFontU(blk.fSize);
        var safePx = 0;
        try {
          if (parentEl && parentEl.clientWidth && parentEl.classList && parentEl.classList.contains('dshwv-textsafe'))
            safePx = parentEl.clientWidth;
        } catch (err) {}
        if (safePx > 0) {
          blk.el.style.maxWidth = '';
          blk.el.style.whiteSpace = '';
          blk.el.style.overflowWrap = '';
          blk.el.style.wordBreak = '';
          return;
        }
        var capPx = compFs && multNow ? (560 * compFs) / multNow : 0;
        if (capPx > 0 && blk.el.scrollWidth > capPx + 2) {
          blk.el.style.maxWidth = capPx + 'px';
          blk.el.style.whiteSpace = 'normal';
          blk.el.style.overflowWrap = 'anywhere';
          blk.el.style.wordBreak = 'break-word';
        } else blk.el.style.whiteSpace = 'nowrap';
      } catch (err) {}
    }
    function registerIfCountdown() {}
    function enableLinkRun(blk2) {
      try {
        var lmd = blk2 && blk2.mod;
        if (!lmd || lmd.type !== 'link') return;
        if (!parentEl || parentEl !== textBox) return;
        var u0 = String(lmd.url || '').trim();
        if (!/^https?:\/\//i.test(u0)) return;
        var lel = blk2.el;
        lel.style.cursor = 'pointer';
        lel.style.pointerEvents = 'auto';
        lel.title = u0;
        lel.addEventListener('click', function (e) {
          try {
            e.preventDefault();
          } catch (err) {}
          try {
            e.stopPropagation();
          } catch (err) {}
          try {
            window.open(u0, '_blank', 'noopener');
          } catch (err) {}
        });
      } catch (err) {}
    }
    var groups = bubbleRowsOf(mods);
    var rows = 0;
    var imgDone = false;
    for (var g = 0; g < groups.length; g++) {
      var grp = groups[g];
      if (!grp || !grp.length) continue;
      if (bubbleIsImgMod(grp[0])) {
        var md = grp[0];
        var pickId = md.imgId || '';
        if (md.type === 'randimg') {
          if (!Array.isArray(md.imgs)) md.imgs = [];
          var pool = [];
          for (var pi0 = 0; pi0 < md.imgs.length; pi0++) {
            var it0 = md.imgs[pi0] || {};
            if (it0.imgId)
              pool.push({
                imgId: it0.imgId,
                w: it0.w
              });
          }
          if (!pool.length) continue;
          var pickIdx = bubblePickLine(pool, md._lastPickImg);
          if (pickIdx === null || pickIdx === void 0 || !pool[pickIdx]) continue;
          md._lastPickImg = pickIdx;
          pickId = pool[pickIdx].imgId;
        }
        if (imgDone || !pickId) continue;
        var im = document.createElement('img');
        im.className = 'dshwv-mimg';
        var scV2 = Number(md.imgScale);
        if (isFinite(scV2) && scV2 > 0)
          im.style.maxWidth = 'calc(var(--dshw-u) * ' + 540 * Math.max(0.1, Math.min(1, scV2)) + ')';
        im.src = '/api/pet/bubble-img.png?id=' + encodeURIComponent(pickId);
        im.alt = '';
        im.draggable = false;
        parentEl.appendChild(im);
        imgDone = true;
        continue;
      }
      for (var s = 0; s < grp.length && rows < ROW_MAX; s += MOD_MAX) {
        var chunk = [];
        for (var c = s; c < grp.length && c < s + MOD_MAX; c++) {
          var cm = grp[c] || {};
          var rowContent = bubbleRowContentOf(cm);
          if (!rowContent || rowContent.txt === '' || rowContent.txt === void 0 || rowContent.txt === null) continue;
          chunk.push(blockOf(cm, rowContent));
        }
        if (!chunk.length) continue;
        if (chunk.length === 1) {
          var blk1 = chunk[0];
          parentEl.appendChild(blk1.el);
          enableLinkRun(blk1);
          registerIfCountdown(blk1);
          maybeWrap(blk1);
          rows++;
          continue;
        }
        var capPx2 = 0;
        try {
          var uCss2 = window.getComputedStyle ? window.getComputedStyle(parentEl).getPropertyValue('--dshw-u') : '';
          var uVal2 = parseFloat(uCss2);
          if (uVal2 > 0) capPx2 = 560 * uVal2;
        } catch (err) {}
        var para = document.createElement('div');
        para.className = 'dshwv-trow dshwv-trowline';
        para.style.textAlign = 'center';
        if (capPx2 > 0) para.style.maxWidth = capPx2 + 'px';
        for (var p = 0; p < chunk.length; p++) {
          var pr = chunk[p];
          var pe = pr.el;
          pe.style.display = 'inline';
          pe.style.verticalAlign = 'baseline';
          pe.style.margin = '0 calc(var(--dshw-u) * 6) 0 0';
          if (!pr.bg) pe.style.padding = '1px 0';
          if (pr.bg) {
            pe.style.boxDecorationBreak = 'clone';
            pe.style.webkitBoxDecorationBreak = 'clone';
          }
          if (!pr.peak) {
            pe.style.whiteSpace = 'normal';
            pe.style.overflowWrap = 'anywhere';
            pe.style.wordBreak = 'break-word';
            pe.style.maxWidth = '';
          }
          para.appendChild(pe);
          enableLinkRun(pr);
        }
        parentEl.appendChild(para);
        for (var p2 = 0; p2 < chunk.length; p2++) registerIfCountdown(chunk[p2]);
        rows++;
      }
    }
  }
  var bubbleLiveMods = null;
  function bubbleRenderModules(mods) {
    try {
      bubbleScene && bubbleScene.kind;
      bubbleLiveMods = Array.isArray(mods) ? mods.slice() : null;
      gifEl.style.display = 'none';
      labelEl.style.display = 'none';
      amountEl.style.display = 'none';
      hintEl.style.display = 'none';
      bubbleRowsTo(textBox, mods);
    } catch (err) {}
  }
  function bubblePreviewInto(container, mods, widthPx, opts) {
    try {
      if (!container) return;
      var o = opts || {};
      container.innerHTML = '';
      var B = Math.max(120, (root && (root.offsetWidth || root.getBoundingClientRect().width)) || 300);
      var hostW = Math.max(
        120,
        (container.parentNode &&
          (container.parentNode.clientWidth || container.parentNode.getBoundingClientRect().width)) ||
          408
      );
      var W = Math.max(120, Math.min(B, hostW));
      container.style.width = W + 'px';
      container.style.transform = 'none';
      container.style.transformOrigin = '';
      container.style.setProperty('--dshw-u', W / 1026 + 'px');
      try {
        container.style.setProperty('--dshw-vx', dshwCenterX + '%');
        container.style.setProperty('--dshw-vy', dshwCenterY + '%');
      } catch (err) {}
      var halfGap = Math.max(0, (hostW - W) / 2);
      var shiftR = Math.min(10, Math.max(0, Math.round(halfGap)));
      container.style.marginLeft = Math.max(0, Math.round(halfGap)) + shiftR + 'px';
      container.style.marginRight = Math.max(0, Math.round(halfGap) - shiftR) + 'px';
      var pop = document.createElement('div');
      pop.className = 'dshwv-minipop';
      pop.style.aspectRatio = 'auto';
      var cropTop = Math.max(2, Math.round(W * 0.012));
      pop.style.height = Math.round((W * 560) / 1026) + cropTop + 'px';
      pop.style.overflow = 'hidden';
      var stage = document.createElement('div');
      stage.style.position = 'absolute';
      stage.style.left = '0';
      stage.style.top = cropTop + 'px';
      stage.style.width = '100%';
      stage.style.height = Math.round((W * 700) / 1026) + 'px';
      try {
        if (o.frame) stage.innerHTML = frameSvgMarkup(o.frame, o.override || null);
        else {
          var svgEl = bubbleBox.querySelector('svg');
          if (svgEl) stage.innerHTML = svgEl.outerHTML;
        }
      } catch (err) {}
      try {
        var tailEls = stage.querySelectorAll('.dshwv-b1, .dshwv-b2');
        for (var t1 = 0; t1 < tailEls.length; t1++)
          try {
            tailEls[t1].style.display = 'none';
          } catch (err) {}
      } catch (err) {}
      var tb = document.createElement('div');
      tb.className = 'dshwv-text';
      tb.style.opacity = '1';
      tb.style.transition = 'none';
      try {
        if (o.frame) tb.style.color = o.frame.textColor ? String(o.frame.textColor) : '';
        else tb.style.color = textBox && textBox.style ? String(textBox.style.color || '') : '';
      } catch (err) {}
      try {
        var stq = o.frame ? frameTextStyleOf(o.frame) : null;
        if (stq) {
          tb.style.left = stq.left;
          tb.style.top = stq.top;
          tb.style.width = stq.width;
          tb.style.height = stq.height;
          try {
            tb.classList.add('dshwv-textsafe');
          } catch (err) {}
        } else if (!o.frame && textBox && textBox.style) {
          tb.style.left = String(textBox.style.left || '');
          tb.style.top = String(textBox.style.top || '');
          tb.style.width = String(textBox.style.width || '');
          tb.style.height = String(textBox.style.height || '');
          try {
            if (textBox.classList && textBox.classList.contains('dshwv-textsafe')) tb.classList.add('dshwv-textsafe');
            else tb.classList.remove('dshwv-textsafe');
          } catch (err) {}
        }
      } catch (err) {}
      stage.appendChild(tb);
      pop.appendChild(stage);
      container.appendChild(pop);
      bubbleRowsTo(tb, mods || []);
    } catch (err) {}
  }
  function whaleClick() {
    if (!bubbleOn) return;
    if (!bubbleShown) {
      bubbleRoundOn = true;
      bubbleSeqIdx = 0;
      bubbleShowSeqNext();
      return;
    }
    if (bubbleTapAdvance) bubbleNext();
    else hideBubble();
  }
  function bubbleNext() {
    if (bubbleRoundOn && bubbleSeqIdx < bubbleSeq.length) bubbleShowSeqNext();
    else hideBubble();
  }
  function hideBubble() {
    bubbleClearAll();
    bubbleRoundOn = false;
    bubbleSeqIdx = 0;
    bubbleScene = null;
    bubbleShown = false;
    timelineClockView.remove();
    bubbleCloseVisual();
  }
  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }
  function viewport() {
    return {
      w: window.innerWidth || document.documentElement.clientWidth || 1280,
      h: window.innerHeight || document.documentElement.clientHeight || 800
    };
  }
  function rightGap() {
    if (!scrollGapOn || scrollGapPx <= 0) return 0;
    // Electron hides the vertical scrollbar. A stored gap only applies if the viewport reserves space for one.
    if (desktopSnap && window.innerWidth <= document.documentElement.clientWidth) return 0;
    return scrollGapPx;
  }
  function render() {
    drawTimelineClock();
  }
  function express() {
    root.style.right = 'auto';
    root.style.bottom = 'auto';
    root.style.left = state.left + 'px';
    state.top = clampWidgetTop(state.top);
    root.style.top = state.top + 'px';
    root.classList.toggle('dshwv-left', !!state.flip);
  }
  function settle() {
    var vp = viewport();
    var w = root.offsetWidth || root.getBoundingClientRect().width || 0;
    var h = root.offsetHeight || root.getBoundingClientRect().height || 0;
    if (drag && drag.active) {
      state.left = clamp(state.left, 0, Math.max(0, vp.w - w - rightGap()));
      state.top = clampWidgetTop(state.top, Math.max(0, vp.h - h));
      express();
      return;
    }
    var maxLFree = Math.max(0, vp.w - w - rightGap());
    var maxLAnchor = Math.max(0, vp.w - w);
    var maxT = Math.max(0, vp.h - h);
    var outOfRange = false;
    if (state.h === 'right') {
      var rawR = vp.w - w - state.hOff - rightGap();
      state.left = clamp(rawR, 0, maxLAnchor);
      if (state.left !== rawR) outOfRange = true;
    } else if (state.h === 'left') {
      var rawL = state.hOff;
      state.left = clamp(rawL, 0, maxLAnchor);
      if (state.left !== rawL) outOfRange = true;
    } else state.left = clamp(state.left, 0, maxLFree);
    if (state.v === 'bottom') {
      var rawB = vp.h - h - state.vOff;
      state.top = clampWidgetTop(rawB, maxT);
      if (state.top !== rawB) outOfRange = true;
    } else if (state.v === 'top') {
      var rawT = state.vOff;
      state.top = clampWidgetTop(rawT, maxT);
      if (state.top !== rawT) outOfRange = true;
    } else state.top = clampWidgetTop(state.top, maxT);
    if (outOfRange) {
      if (state.h === 'right') state.hOff = clamp(state.hOff, 0, Math.max(0, vp.w - w - rightGap()));
      else if (state.h === 'left') state.hOff = clamp(state.hOff, 0, maxLAnchor);
      if (state.v === 'bottom') state.vOff = clamp(state.vOff, 0, Math.max(0, maxT - widgetTopMin()));
      else if (state.v === 'top') state.vOff = clamp(state.vOff, widgetTopMin(), maxT);
      try {
        saveAnchorPos();
      } catch (err) {}
    }
    refreshFlip();
  }
  function snapBounds(vp) {
    var b = {
      L: 0,
      T: 0,
      R: vp.w,
      B: vp.h,
      F: vp.w / 2
    };
    try {
      var cfg = snapConfig;
      if (!cfg || cfg.mode === 'off') return b;
      if (cfg.mode === 'px') {
        b.L = cfg.px.L;
        b.T = cfg.px.T;
        b.R = vp.w - cfg.px.R;
        b.B = vp.h - cfg.px.B;
        b.F = cfg.px.F;
      } else {
        b.L = (vp.w * cfg.ratio.L) / 100;
        b.T = (vp.h * cfg.ratio.T) / 100;
        b.R = (vp.w * (100 - cfg.ratio.R)) / 100;
        b.B = (vp.h * (100 - cfg.ratio.B)) / 100;
        b.F = (vp.w * cfg.ratio.F) / 100;
      }
    } catch (err) {}
    return b;
  }
  function edgeWithin(start, end, startLimit, endLimit) {
    const nearStart = startLimit > 0 && start <= startLimit;
    const nearEnd = endLimit > 0 && end <= endLimit;
    if (nearStart && (!nearEnd || start < end)) return 'start';
    return nearEnd ? 'end' : null;
  }
  function snapZones(left, top, width, height, vp) {
    var out = {
      zH: null,
      zV: null,
      flip: false
    };
    try {
      var cfg = snapConfig;
      if (!cfg || cfg.mode === 'off') return out;
      const bounds = snapBounds(vp);
      const art = artCenterAt(left, top, width, height, state.flip);
      out.flip = art.cx < bounds.F;
      if (desktopSnap) {
        const maxLeft = Math.max(0, vp.w - width - rightGap());
        const maxTop = Math.max(0, vp.h - height);
        // Measure the remaining travel to the dock, regardless of pet size or which way it faces.
        const horizontal = edgeWithin(Math.max(0, left), Math.max(0, maxLeft - left), bounds.L, vp.w - bounds.R);
        const vertical = edgeWithin(Math.max(0, top - clampWidgetTop(0, maxTop)), Math.max(0, maxTop - top), bounds.T, vp.h - bounds.B);
        out.zH = horizontal === 'start' ? 'left' : horizontal === 'end' ? 'right' : null;
        out.zV = vertical === 'start' ? 'top' : vertical === 'end' ? 'bottom' : null;
      } else {
        if (art.cx < bounds.L) out.zH = 'left';
        else if (art.cx > bounds.R) out.zH = 'right';
        if (top + height / 2 < bounds.T) out.zV = 'top';
        else if (art.cy > bounds.B) out.zV = 'bottom';
      }
    } catch (err) {}
    return out;
  }
  function refreshFlip() {
    try {
      if (state.h === 'left') state.flip = true;
      else if (state.h === 'right') state.flip = false;
      else {
        var w = root.offsetWidth || root.getBoundingClientRect().width || 0;
        var h = root.offsetHeight || root.getBoundingClientRect().height || 0;
        var ac = artCenterAt(state.left, state.top, w, h, !!state.flip);
        var vp = viewport();
        state.flip = ac.cx < snapBounds(vp).F;
      }
      express();
    } catch (err) {}
  }
  function artCenterAt(left, top, w, h, flipped) {
    var iw = Math.max(1, w * 0.5945);
    var cx = flipped ? left + iw / 2 : left + w - iw / 2;
    var cy = top + h - iw / 2;
    return {
      cx: cx,
      cy: cy
    };
  }
  var soundOn = true;
  var soundVol = 0.9;
  var pressOn = true;
  var soundSet = 'duck';
  var bubbleOn = true;
  var scrollGapOn = false;
  var scrollGapPx = 17;
  var menuBtnHide = false;
  var configLoaded = false;
  let sizeSaveVersion = 0;
  let sizeWrite = null;
  var configSavePending = false;
  var dshwvToastEl = null;
  var dshwvToastTimer = null;
  function dshwvToast(msg, kind, ms) {
    try {
      var isOk = kind === 'ok';
      if (!dshwvToastEl || !dshwvToastEl.parentNode) {
        var el = document.createElement('div');
        el.style.cssText =
          'position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:2147483600;max-width:min(560px,calc(100vw - 32px));box-sizing:border-box;line-height:1.6;pointer-events:none;text-align:center';
        dshwBodyAppend(el);
        dshwvToastEl = el;
      }
      dshwvToastEl.style.padding = isOk ? '7px 14px' : '10px 14px';
      dshwvToastEl.style.borderRadius = '10px';
      dshwvToastEl.style.fontSize = isOk ? '12px' : '13px';
      dshwvToastEl.style.background = isOk ? '#fff' : '#8a1f1f';
      dshwvToastEl.style.color = isOk ? '#503735' : '#fff';
      dshwvToastEl.style.border = isOk ? '1px solid rgba(108,73,63,.35)' : 'none';
      dshwvToastEl.style.boxShadow = isOk ? '0 8px 22px rgba(48,33,32,.18)' : '0 6px 20px rgba(0,0,0,.28)';
      dshwvToastEl.style.fontWeight = isOk ? '600' : '';
      dshwvToastEl.innerHTML = msg;
      if (dshwvToastTimer) clearTimeout(dshwvToastTimer);
      dshwvToastTimer = setTimeout(
        function () {
          try {
            if (dshwvToastEl) dshwBodyDetach(dshwvToastEl);
          } catch (err) {}
          dshwvToastEl = null;
        },
        typeof ms === 'number' ? ms : isOk ? 1400 : 8e3
      );
    } catch (err) {}
  }
  function configPayload() {
    return JSON.stringify({
      scale: state.scale,
      sound: soundOn,
      pressOn: pressOn,
      vol: soundVol,
      soundSet: soundSet,
      bubbleOn: bubbleOn,
      scrollGapOn: scrollGapOn,
      scrollGapPx: scrollGapPx,
      menuBtnHide: menuBtnHide
    });
  }
  async function configPut(payload, retried) {
    try {
      const data = await requestJson(SIZE_URL, {method:'PUT',
        headers:{'Content-Type':'application/json'}, body:payload}, '桌宠设置未保存');
      if (data?.ok !== true) throw new Error('桌宠设置响应无效');
      return true;
    } catch (error) {
      if (!retried && (!error.status || error.status >= 500)) {
        await new Promise(resolve => setTimeout(resolve, 900));
        return configPut(payload, true);
      }
      void reportDiagnostic('ui.request_failed', error);
      dshwvToast('桌宠设置未保存，请重试', 'no');
      return false;
    }
  }
  function saveConfig() {
    if (!configLoaded) {
      configSavePending = true;
      return null;
    }
    try {
      const version = ++sizeSaveVersion;
      const payload = configPayload();
      // Finish an in-flight retry before writing the newest slider value.
      const write = (sizeWrite || Promise.resolve()).then(() =>
        version === sizeSaveVersion ? configPut(payload, false) : true
      );
      sizeWrite = write;
      const clear = () => { if (sizeWrite === write) sizeWrite = null; };
      write.then(clear, clear);
      saveAnchorPos();
      return write;
    } catch (err) {
      void reportDiagnostic('ui.action_failed', err);
      dshwvToast('桌宠设置未保存，请重试', 'no');
      return null;
    }
  }
  function saveAnchorPos() {
    try {
      var vp = viewport();
      var w = root.offsetWidth || root.getBoundingClientRect().width || 0;
      var h = root.offsetHeight || root.getBoundingClientRect().height || 0;
      var leftDist = isFinite(state.left) ? state.left : 0;
      var rightDist = vp.w - leftDist - w;
      var topDist = isFinite(state.top) ? state.top : 0;
      var bottomDist = vp.h - topDist - h;
      var hAnchor = leftDist <= rightDist ? 'left' : 'right';
      var hDistRaw = Math.max(0, Math.round(Math.min(leftDist, rightDist)));
      var hDist = hAnchor === 'right' && scrollGapOn ? Math.max(0, hDistRaw - rightGap()) : hDistRaw;
      localStorage.setItem(
        'timeline.whale.pos',
        JSON.stringify({
          v: 2,
          hAnchor: hAnchor,
          hDist: hDist,
          vAnchor: topDist <= bottomDist ? 'top' : 'bottom',
          vDist: Math.max(0, Math.round(Math.min(topDist, bottomDist)))
        })
      );
    } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
  }
  function setBubbleOn(v) {
    bubbleOn = !!v;
    bubbleToggle.checked = bubbleOn;
    if (!bubbleOn) hideBubble();
    saveConfig();
  }
  function setScrollGapOn(v) {
    scrollGapOn = !!v;
    scrollGapToggle.checked = scrollGapOn;
    scrollGapInput.disabled = !scrollGapOn;
    saveConfig();
    settle();
  }
  function setScrollGapPx(v) {
    if (!scrollGapOn) return;
    var n = Math.max(0, Math.round(Number(v) || 0));
    scrollGapPx = n;
    scrollGapInput.value = String(n);
    saveConfig();
    settle();
  }
  function dshwvTouchUI() {
    try {
      if (typeof window !== 'undefined' && window.matchMedia) {
        if (window.matchMedia('(hover: none)').matches) return true;
        if (window.matchMedia('(pointer: coarse)').matches && (navigator.maxTouchPoints || 0) > 0) return true;
      }
      if (typeof window !== 'undefined' && typeof navigator !== 'undefined')
        return (navigator.maxTouchPoints || 0) > 0 && 'ontouchstart' in window;
    } catch (err) {}
    return false;
  }
  function applyMenuBtnHideUI() {
    try {
      menuBtn.classList.toggle('dshwv-menu-btn-hidden', menuBtnHide);
      if (menuBtnHide) menuBtn.classList.remove('dshwv-menu-btn-visible');
      else if (dshwvTouchUI()) menuBtn.classList.add('dshwv-menu-btn-visible');
    } catch (err) {}
  }
  function setMenuBtnHide(v) {
    menuBtnHide = !!v;
    if (menuHideToggle) menuHideToggle.checked = menuBtnHide;
    saveConfig();
    applyMenuBtnHideUI();
  }
  function scaleToDisplay(s) {
    return Math.round((s - MIN_SCALE) / ((MAX_SCALE - MIN_SCALE) / 19)) + 1;
  }
  function setScale(v) {
    var next = Math.round(Math.min(MAX_SCALE, Math.max(MIN_SCALE, Number(v))) * 10) / 10;
    var prevTrans = root.style.transition;
    root.style.transition = 'none';
    var rect = root.getBoundingClientRect();
    var fx = state.flip ? rect.left : rect.right;
    var fy = rect.bottom;
    state.scale = next;
    root.style.setProperty('--dshw-scale', String(next));
    scaleInput.value = String(next);
    scaleNumber.value = String(scaleToDisplay(next));
    saveConfig();
    var r2 = root.getBoundingClientRect();
    var vp = viewport();
    if (state.flip) state.left = Math.min(Math.max(fx, 0), Math.max(0, vp.w - r2.width));
    else state.left = Math.min(Math.max(fx - r2.width, 0), Math.max(0, vp.w - r2.width));
    state.top = clampWidgetTop(Math.min(Math.max(fy - r2.height, 0), Math.max(0, vp.h - r2.height)));
    express();
    requestAnimationFrame(function () {
      root.style.transition = prevTrans;
    });
  }
  function setVol(v) {
    var next = Math.round(Math.min(1, Math.max(0, Number(v))) * 100) / 100;
    soundVol = next;
    volInput.value = String(next);
    volPct.textContent = Math.round(next * 100) + '%';
    try {
      if (pressAudio) pressAudio.volume = next;
      if (releaseAudio) releaseAudio.volume = next;
    } catch (err) {}
    saveConfig();
  }
  var dshwvSndDbg = [];
  try {
    runtimeFlags.__dshwvSndDbg = dshwvSndDbg;
  } catch (err) {}
  function setSoundOn(v) {
    soundOn = v !== false;
    try {
      soundToggle.checked = soundOn;
    } catch (err) {}
    if (!soundOn) dshwvAudioSuspendNow();
    else
      try {
        applySoundSet();
      } catch (err) {}
    try {
      var p = saveConfig();
      if (p && typeof p.then === 'function') p.catch(function () {});
    } catch (err) {}
  }
  function setSoundSet(v) {
    if (openSoundSettingsPanel.active) {
      openSoundSettingsPanel.active.choose(v);
      return;
    }
    soundSet = typeof v === 'string' && v ? v : 'duck';
    setAudioBtnText(audioGroupName(soundSet));
    applySoundSet();
    saveConfig();
  }
  var SQUISH = 'scaleY(0.88) scaleX(1.05)';
  var PRESS_VISUAL_TAP_MS = 32;
  var pressVisualStartedAt = 0;
  var pressAudio = null;
  var releaseAudio = null;
  var pressing = false;
  var pressEnded = false;
  var releasePlayed = false;
  function soundSlotUrls(slot, groupId) {
    var gid = String(groupId || soundSet || 'duck');
    if (audioGroupSlotEmpty(gid, slot))
      return {
        url: '',
        alt: '',
        empty: true
      };
    var frag = '';
    for (var i = 0; i < audioGroups.length; i++) {
      var g = audioGroups[i];
      if (g && g.id === gid) {
        frag = String(g[slot] || '');
        break;
      }
    }
    var legacy = '/api/pet/sound/' + (slot === 'press' ? 'press' : 'release') + '.mp3?set=' + encodeURIComponent(gid);
    if (!frag)
      return {
        url: legacy,
        alt: '',
        empty: false
      };
    return {
      url: '/api/pet/audio-fragment?id=' + encodeURIComponent(frag),
      alt: legacy,
      empty: false
    };
  }
  function applySoundSet() {
    try {
      pressEnded = false;
      releasePlayed = false;
      var pu = soundSlotUrls('press');
      var ru = soundSlotUrls('release');
      if (pu.empty) pressAudio = null;
      else {
        pressAudio = dshwvSound(pu.url);
        pressAudio._alt = pu.alt || '';
        pressAudio.preload = 'auto';
        pressAudio.volume = soundVol;
      }
      if (ru.empty) releaseAudio = null;
      else {
        releaseAudio = dshwvSound(ru.url);
        releaseAudio._alt = ru.alt || '';
        releaseAudio.preload = 'auto';
        releaseAudio.volume = soundVol;
      }
      dshwvWarm([pu.empty ? '' : pu.url, ru.empty ? '' : ru.url]);
    } catch (err) {}
  }
  function playPress() {
    if (!soundOn) return;
    if (releaseAudio) {
      releaseAudio.pause();
      releaseAudio.currentTime = 0;
    }
    pressEnded = false;
    releasePlayed = false;
    if (!pressAudio) {
      pressEnded = true;
      return;
    }
    try {
      pressAudio.onended = function () {
        pressEnded = true;
        if (!pressing && !releasePlayed) playRelease();
      };
      pressAudio.currentTime = 0;
      var p = pressAudio.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    } catch (err) {}
  }
  var RELEASE_LEAD_MS = 40;
  function playRelease() {
    if (releasePlayed || !releaseAudio || !soundOn) return;
    releasePlayed = true;
    try {
      releaseAudio.currentTime = 0;
      var p = releaseAudio.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    } catch (err) {}
  }
  function playReleaseAt(delaySec) {
    if (releasePlayed || !releaseAudio || !soundOn) return;
    releasePlayed = true;
    try {
      releaseAudio.currentTime = 0;
      if (delaySec > 0 && typeof releaseAudio.playAt === 'function') {
        releaseAudio.playAt(delaySec);
        return;
      }
      var p = releaseAudio.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    } catch (err) {}
  }
  function pressDown() {
    pressVisualStartedAt = performance.now();
    body.style.transform = SQUISH;
    pressing = true;
    if (pressOn === false) return;
    playPress();
  }
  function pressUp() {
    if (performance.now() - pressVisualStartedAt < PRESS_VISUAL_TAP_MS) {
      var previousTransition = body.style.transition;
      body.style.transition = 'none';
      body.style.transform = SQUISH;
      body.offsetWidth;
      body.style.transition = previousTransition;
    }
    body.style.transform = 'scaleY(1) scaleX(1)';
    pressing = false;
    if (pressOn === false) {
      try {
        releasePlayed = true;
      } catch (err) {}
      return;
    }
    if (pressEnded) {
      playRelease();
      return;
    }
    var durKnown = false;
    var remainSec = 0;
    try {
      var dur = pressAudio ? pressAudio.duration : 0;
      if (isFinite(dur) && dur > 0) {
        durKnown = true;
        remainSec = Math.max(0, dur - pressAudio.currentTime);
      }
    } catch (err) {}
    if (durKnown) {
      playReleaseAt(Math.max(0, remainSec - RELEASE_LEAD_MS / 1e3));
      return;
    }
  }
  var menuOpen = false;
  var menuClosedAt = 0;
  function toggleMenu() {
    try {
      resyncSizeCfg();
    } catch (err) {}
    menuOpen = !menuOpen;
    menuBox.inert = !menuOpen;
    menuBtn.setAttribute('aria-expanded', String(menuOpen));
    if (menuOpen) positionMenu();
    menuBox.classList.toggle('dshwv-menu-open', menuOpen);
    if (menuOpen && !menuBtnHide) menuBtn.classList.add('dshwv-menu-btn-visible');
    if (!menuOpen) about.reset();
  }
  function closeMenu() {
    menuOpen = false;
    about.reset();
    menuBox.inert = true;
    menuBtn.setAttribute('aria-expanded', 'false');
    menuClosedAt = Date.now();
    menuBox.classList.remove('dshwv-menu-open');
    closeRolePanel();
    closeAudioGroupPanel();
    root.style.transition = '';
    snapCheck();
  }
  function snapCheck() {
    if (!snapConfig || snapConfig.mode === 'off') return;
    var rect = root.getBoundingClientRect();
    var vp = viewport();
    var w = rect.width,
      h = rect.height;
    var left = rect.left,
      top = rect.top;
    var z = snapZones(left, top, w, h, vp);
    var moved = false;
    if (z.zH === 'left') {
      state.h = 'left';
      state.hOff = 0;
      left = 0;
      moved = true;
    } else if (z.zH === 'right') {
      state.h = 'right';
      state.hOff = 0;
      left = vp.w - w - rightGap();
      moved = true;
    } else {
      state.h = null;
      state.hOff = left;
    }
    if (z.zV === 'top') {
      state.v = 'top';
      state.vOff = 0;
      top = 0;
      moved = true;
    } else if (z.zV === 'bottom') {
      state.v = 'bottom';
      state.vOff = 0;
      top = Math.max(0, vp.h - h);
      moved = true;
    } else {
      state.v = 'bottom';
      state.vOff = Math.max(0, vp.h - top - h);
    }
    state.flip = z.flip;
    if (moved) {
      state.left = left;
      state.top = top;
      settle();
    } else express();
  }
  function positionMenu() {
    try {
      var r = root.getBoundingClientRect();
      var b = menuBtn.getBoundingClientRect();
      var vp = viewport();
      var onLeft = r.left + r.width / 2 < vp.w / 2;
      var preferredLeft = onLeft ? b.left : b.right - menuBox.offsetWidth;
      menuBox.style.left = Math.max(6, Math.min(preferredLeft, vp.w - menuBox.offsetWidth - 6)) + 'px';
      menuBox.style.right = 'auto';
      menuBox.style.transformOrigin = onLeft ? 'bottom left' : 'bottom right';
      var assetTop = r.bottom - r.height * 0.5945;
      menuBox.style.bottom = Math.max(6, Math.min(vp.h - assetTop + 6, vp.h - menuBox.offsetHeight - 6)) + 'px';
      menuBox.style.top = 'auto';
    } catch (err) {}
  }
  var ROLE_URL = '/api/pet/roles.json';
  var currentRole = {
    id: 'default',
    name: '小微风',
    url: IMG_URL
  };
  var roleList = [];
  function loadRoles() {
    try {
      petRequest(ROLE_URL, {
        cache: 'no-store'
      })
        .then(function (d) {
          if (!d || !d.ok || !Array.isArray(d.roles)) return;
          roleList = d.roles;
          renderRolePanel();
          var saved = '';
          try {
            saved = localStorage.getItem('timeline.whale.role') || '';
          } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
          var found = null;
          for (var i = 0; i < roleList.length; i++)
            if (roleList[i].id === saved) {
              found = roleList[i];
              break;
            }
          if (found)
            if (currentRole.id !== found.id) applyRole(found.id, found.name, found.url);
            else renderRolePanel();
          else if (saved && saved !== 'default') applyRole('default', '小微风', IMG_URL);
        })
        .catch(function () {});
    } catch (err) {}
  }
  function setRoleBtnText(t) {
    try {
      roleBtnLabel.textContent = t;
    } catch (err) {}
  }
  function setAudioBtnText(t) {
    try {
      audioGroupBtnLabel.textContent = t;
    } catch (err) {}
  }
  var MARQ_SPEED = 40;
  function bindNameMarquee(item, nameEl) {
    try {
      if (!item || !nameEl) return;
      var timer = null;
      function stop() {
        try {
          if (timer) {
            clearTimeout(timer);
            timer = null;
          }
          var t = nameEl.querySelector('.dshwv-nameinner');
          if (!t) return;
          t.style.transitionTimingFunction = '';
          t.style.transitionDuration = '';
          t.style.transform = '';
          while (t.children && t.children.length > 1) t.removeChild(t.children[t.children.length - 1]);
        } catch (err) {}
      }
      function distOf() {
        try {
          var t = nameEl.querySelector('.dshwv-nameinner');
          if (!t) return 0;
          return t.scrollWidth / 2;
        } catch (err) {
          return 0;
        }
      }
      function textWOf() {
        try {
          var t = nameEl.querySelector('.dshwv-nameinner');
          if (!t || !t.children || !t.children.length) return 0;
          return t.children[0].offsetWidth || 0;
        } catch (err) {
          return 0;
        }
      }
      function ensureDup() {
        var t = nameEl.querySelector('.dshwv-nameinner');
        if (!t || !t.children || t.children.length >= 2) return t;
        var first = t.children[0];
        var c = document.createElement('span');
        c.className = 'dshwv-namecopy';
        c.textContent = first.textContent;
        t.appendChild(c);
        return t;
      }
      function cycle() {
        var dist = distOf();
        var dur = Math.max(200, (dist / MARQ_SPEED) * 1e3);
        timer = setTimeout(function () {
          try {
            cycle();
          } catch (err) {}
        }, dur + 40);
        var t = nameEl.querySelector('.dshwv-nameinner');
        if (!t) return;
        t.style.transitionTimingFunction = 'linear';
        t.style.transitionDuration = '0ms';
        t.style.transform = 'translateX(0px)';
        t.offsetWidth;
        t.style.transitionDuration = dur + 'ms';
        t.style.transform = 'translateX(' + -dist + 'px)';
      }
      item.addEventListener('mouseenter', function () {
        try {
          stop();
          if (textWOf() <= nameEl.clientWidth + 1) return;
          ensureDup();
          cycle();
        } catch (err) {}
      });
      item.addEventListener('mouseleave', stop);
    } catch (err) {}
  }
  function makeNameCell(className, text) {
    var outer = document.createElement('span');
    outer.className = className;
    var inner = document.createElement('span');
    inner.className = 'dshwv-nameinner';
    var c = document.createElement('span');
    c.className = 'dshwv-namecopy';
    c.textContent = text;
    inner.appendChild(c);
    outer.appendChild(inner);
    return outer;
  }
  function applyRole(id, name, url) {
    currentRole = {
      id: id,
      name: name,
      url: url
    };
    img.src = url;
    setRoleBtnText(name);
    try {
      localStorage.setItem('timeline.whale.role', id);
    } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
    hitReady = false;
    hitFailed = false;
    setupHitTest(url);
    closeRolePanel();
    renderRolePanel();
  }
  function roleUrl(id) {
    if (id === 'default') return IMG_URL;
    return '/api/pet/role-image.png?id=' + encodeURIComponent(id);
  }
  function toggleRolePanel() {
    if (rolePanel.classList.contains('dshwv-rolelist-open')) {
      closeRolePanel();
      return;
    }
    try {
      var b = roleBtn.getBoundingClientRect();
      var vp = viewport();
      var panelW = Math.max(200, Math.round(b.width));
      rolePanel.style.width = panelW + 'px';
      rolePanel.style.left = Math.max(4, Math.min(b.left, vp.w - panelW - 4)) + 'px';
      rolePanel.style.top = b.bottom + 6 + 'px';
      rolePanel.style.display = 'block';
      rolePanel.classList.add('dshwv-rolelist-open');
    } catch (err) {}
  }
  function closeRolePanel() {
    rolePanel.classList.remove('dshwv-rolelist-open');
    rolePanel.style.display = 'none';
  }
  function renderRolePanel() {
    try {
      rolePanel.innerHTML = '';
      roleList.forEach(function (r) {
        var item = document.createElement('div');
        item.className = 'dshwv-roleitem' + (currentRole.id === r.id ? ' dshwv-roleitem-cur' : '');
        var thumb = document.createElement('img');
        thumb.className = 'dshwv-rolethumb';
        thumb.src = r.url;
        thumb.alt = '';
        thumb.draggable = false;
        var name = makeNameCell('dshwv-rolename', r.name);
        var nameWrap = document.createElement('span');
        nameWrap.className = 'dshwv-rolenamewrap';
        if (r.format === 'gif' || r.format === 'apng') {
          var gifTag = document.createElement('span');
          gifTag.className = 'dshwv-roleGifTag';
          gifTag.textContent = r.format === 'apng' ? 'APNG' : 'GIF';
          nameWrap.appendChild(gifTag);
        }
        nameWrap.appendChild(name);
        item.appendChild(thumb);
        item.appendChild(nameWrap);
        var pin = document.createElement('button');
        pin.type = 'button';
        pin.className = 'dshwv-rolepin' + (r.pinned ? ' on' : '');
        pin.textContent = '📌';
        pin.title = r.pinned ? '取消置顶' : '置顶';
        pin.addEventListener('click', function (e) {
          e.stopPropagation();
          togglePin(r.id, !r.pinned);
        });
        item.appendChild(pin);
        if (r.id !== 'default') {
          var del = document.createElement('button');
          del.type = 'button';
          del.className = 'dshwv-roledel';
          del.textContent = '✕';
          del.title = '删除角色';
          del.addEventListener('click', function (e) {
            e.stopPropagation();
            deleteRole(r.id);
          });
          item.appendChild(del);
        }
        item.addEventListener('click', function () {
          applyRole(r.id, r.name, roleUrl(r.id));
        });
        bindNameMarquee(item, name);
        rolePanel.appendChild(item);
      });
    } catch (err) {}
  }
  function togglePin(id, pinned) {
    try {
      petRequest('/api/pet/role-pin.json', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          id: id,
          pinned: pinned
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.roles)) {
            roleList = d.roles;
            renderRolePanel();
          }
        })
        .catch(function () {});
    } catch (err) {}
  }
  var confirmCb = null;
  function showConfirm(text, cb, okLabel) {
    confirmCb = cb || null;
    try {
      confirmMask.style.setProperty('z-index', '40000', 'important');
    } catch (err) {}
    confirmText.textContent = text;
    try {
      if (!okLabel) okLabel = String(text || '').indexOf('删除') !== -1 ? '删除' : '确定';
      confirmYesBtn.textContent = okLabel;
    } catch (err) {}
    showEditor(confirmMask);
  }
  function hideConfirm() {
    hideEditor(confirmMask);
    confirmCb = null;
  }
  function deleteRole(id) {
    var r = null;
    for (var i = 0; i < roleList.length; i++)
      if (roleList[i].id === id) {
        r = roleList[i];
        break;
      }
    showConfirm('确定删除角色「' + (r ? r.name : id) + '」吗？', function () {
      try {
        petRequest('/api/pet/role-delete.json', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            id: id
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.roles)) {
              roleList = d.roles;
              renderRolePanel();
              if (currentRole.id === id) applyRole('default', '小微风', IMG_URL);
            }
          })
          .catch(function () {});
      } catch (err) {}
    });
  }
  var cropState = null;
  var cropTarget = 'role';
  var cropTargetCb = null;
  function countGifFrames(bytes) {
    try {
      var head = '';
      for (var i = 0; i < 6; i++) head += String.fromCharCode(bytes[i]);
      if (head !== 'GIF87a' && head !== 'GIF89a') return 1;
      var flags = bytes[10];
      var hasGct = (flags & 128) !== 0;
      var gctSize = 3 * (1 << (1 + (flags & 7)));
      var pos = 13 + (hasGct ? gctSize : 0);
      var frames = 0;
      while (pos + 1 < bytes.length) {
        var b = bytes[pos];
        if (b === 59) break;
        if (b === 44) {
          frames++;
          var lctFlag = bytes[pos + 9] & 128;
          var lctSize = lctFlag ? 3 * (1 << (1 + (bytes[pos + 9] & 7))) : 0;
          pos += 10 + lctSize;
          if (pos >= bytes.length) break;
          pos++;
          while (pos < bytes.length) {
            var sz = bytes[pos];
            pos++;
            if (sz === 0) break;
            pos += sz;
          }
        } else if (b === 33) {
          pos += 2;
          while (pos < bytes.length) {
            var sz2 = bytes[pos];
            pos++;
            if (sz2 === 0) break;
            pos += sz2;
          }
        } else break;
      }
      return Math.max(1, frames);
    } catch (err) {
      return 1;
    }
  }
  function isAnimatedPng(bytes) {
    try {
      if (bytes.length < 8) return false;
      for (var s = 0; s < 8; s++) if (bytes[s] !== [137, 80, 78, 71, 13, 10, 26, 10][s]) return false;
      var pos = 8;
      while (pos + 8 <= bytes.length) {
        var len = (bytes[pos] << 24) | (bytes[pos + 1] << 16) | (bytes[pos + 2] << 8) | bytes[pos + 3];
        var type = '';
        for (var i = 0; i < 4; i++) type += String.fromCharCode(bytes[pos + 4 + i]);
        if (type === 'acTL') return true;
        if (type === 'IEND') return false;
        pos += 12 + len;
      }
      return false;
    } catch (err) {
      return false;
    }
  }
  function onRoleFileChosen(input) {
    try {
      var f = input && input.files && input.files[0];
      input.value = '';
      if (!f) return;
      if (!/^image\//.test(f.type)) return;
      var reader = new FileReader();
      reader.onload = function () {
        try {
          var buf = new Uint8Array(reader.result);
          var isGifFile = /^image\/gif$/i.test(f.type) || /.gif$/i.test(f.name);
          var isPngFile = /^image\/png$/i.test(f.type) || /.png$/i.test(f.name);
          var animType = null;
          if (isGifFile) {
            if (countGifFrames(buf) > 1) animType = 'gif';
          } else if (isPngFile) if (isAnimatedPng(buf)) animType = 'apng';
          if (animType) {
            var fr = new FileReader();
            fr.onload = function () {
              openGifRoleModal(fr.result, f.name, animType);
            };
            fr.readAsDataURL(f);
            return;
          }
        } catch (err) {}
        var dr = new FileReader();
        dr.onload = function () {
          openCropModal(dr.result, f.name);
        };
        dr.readAsDataURL(f);
      };
      reader.readAsArrayBuffer(f);
    } catch (err) {}
  }
  function openCropModal(dataUrl, fileName, target, cb) {
    try {
      cropTarget = target === 'bubble-img' ? 'bubble-img' : 'role';
      cropTargetCb = typeof cb === 'function' ? cb : null;
      var imgEl = new Image();
      imgEl.onload = function () {
        cropState = {
          img: imgEl,
          zoom: 1,
          ox: 0,
          oy: 0,
          rotation: 0,
          flipH: false,
          flipV: false,
          baseScale: Math.max(CROP_BOX / imgEl.width, CROP_BOX / imgEl.height)
        };
        cropNameInput.value = '';
        cropZoom.value = '1';
        cropZoomNum.value = '100';
        cropAngle.value = '0';
        cropAngleNum.value = '0';
        positionCrop();
        dshwLayerUp(cropMask, 2e4);
        showEditor(cropMask);
      };
      imgEl.onerror = function () {};
      imgEl.src = dataUrl;
    } catch (err) {}
  }
  function clampAngle(v) {
    var n = Number(v);
    if (!isFinite(n)) return 0;
    return Math.min(360, Math.max(-360, Math.round(n)));
  }
  function cropDisplaySize() {
    var s = cropState.baseScale * cropState.zoom;
    var w = cropState.img.width * s;
    var h = cropState.img.height * s;
    var rad = (cropState.rotation * Math.PI) / 180;
    var c = Math.abs(Math.cos(rad));
    var sn = Math.abs(Math.sin(rad));
    return {
      w: w * c + h * sn,
      h: w * sn + h * c,
      s: s
    };
  }
  function positionCrop() {
    if (!cropState) return;
    var d = cropDisplaySize();
    var maxOx = Math.max(0, (d.w - CROP_BOX) / 2);
    var maxOy = Math.max(0, (d.h - CROP_BOX) / 2);
    cropState.ox = Math.min(maxOx, Math.max(-maxOx, cropState.ox));
    cropState.oy = Math.min(maxOy, Math.max(-maxOy, cropState.oy));
    drawCrop();
  }
  function drawCrop() {
    try {
      if (!cropState) return;
      var ctx = cropCanvas.getContext('2d');
      var s = cropState.baseScale * cropState.zoom;
      var rad = (cropState.rotation * Math.PI) / 180;
      var w = cropState.img.width * s;
      var h = cropState.img.height * s;
      ctx.clearRect(0, 0, CROP_BOX, CROP_BOX);
      ctx.save();
      ctx.translate(CROP_BOX / 2 + cropState.ox, CROP_BOX / 2 + cropState.oy);
      ctx.rotate(rad);
      ctx.scale(cropState.flipH ? -1 : 1, cropState.flipV ? -1 : 1);
      ctx.drawImage(cropState.img, -w / 2, -h / 2, w, h);
      ctx.restore();
    } catch (err) {}
  }
  var cropDrag = null;
  function onCropDown(e) {
    if (!cropState) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    cropDrag = {
      x: e.clientX,
      y: e.clientY,
      ox: cropState.ox,
      oy: cropState.oy
    };
  }
  function onCropMove(e) {
    if (!cropDrag || !cropState) return;
    cropState.ox = cropDrag.ox + (e.clientX - cropDrag.x);
    cropState.oy = cropDrag.oy + (e.clientY - cropDrag.y);
    positionCrop();
  }
  function onCropUp() {
    cropDrag = null;
  }
  function onCropWheel(e) {
    if (!cropState) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    var delta = 0.05 * (e.deltaY > 0 ? -1 : 1);
    cropState.zoom = Math.min(3, Math.max(0.3, cropState.zoom + delta));
    cropZoom.value = String(Math.round(cropState.zoom * 100) / 100);
    cropZoomNum.value = String(Math.round(cropState.zoom * 100));
    positionCrop();
  }
  function resetCrop() {
    if (!cropState) return;
    cropState.zoom = 1;
    cropState.ox = 0;
    cropState.oy = 0;
    cropState.rotation = 0;
    cropState.flipH = false;
    cropState.flipV = false;
    cropZoom.value = '1';
    cropZoomNum.value = '100';
    cropAngle.value = '0';
    cropAngleNum.value = '0';
    cropFlipHBtn.classList.remove('dshwv-cropflip-on');
    cropFlipVBtn.classList.remove('dshwv-cropflip-on');
    positionCrop();
  }
  var cropFlipTimer = null;
  function flipCrop(axis) {
    if (!cropState) return;
    try {
      if (cropFlipTimer) {
        clearTimeout(cropFlipTimer);
        cropFlipTimer = null;
      }
    } catch (err) {}
    var flipTarget = axis === 'H' ? 'scaleX(-1)' : 'scaleY(-1)';
    cropCanvas.style.transition = 'transform .3s ease';
    cropCanvas.style.transform = flipTarget;
    cropFlipTimer = setTimeout(function () {
      cropFlipTimer = null;
      try {
        if (axis === 'H') {
          cropState.flipH = !cropState.flipH;
          cropFlipHBtn.classList.toggle('dshwv-cropflip-on', cropState.flipH);
        } else {
          cropState.flipV = !cropState.flipV;
          cropFlipVBtn.classList.toggle('dshwv-cropflip-on', cropState.flipV);
        }
        positionCrop();
        requestAnimationFrame(function () {
          cropCanvas.style.transition = '';
          cropCanvas.style.transform = '';
        });
      } catch (err) {}
    }, 300);
  }
  function confirmCrop() {
    try {
      if (!cropState) return;
      var toBubbleImg = cropTarget === 'bubble-img';
      var name = (cropNameInput.value || '').trim().slice(0, 16) || (toBubbleImg ? '泡泡图' : '新角色');
      var s = cropState.baseScale * cropState.zoom;
      var k = 610 / CROP_BOX;
      var rad = (cropState.rotation * Math.PI) / 180;
      var w = cropState.img.width * s * k;
      var h = cropState.img.height * s * k;
      var out = document.createElement('canvas');
      out.width = 610;
      out.height = 610;
      var octx = out.getContext('2d');
      octx.translate(305 + cropState.ox * k, 305 + cropState.oy * k);
      octx.rotate(rad);
      octx.scale(cropState.flipH ? -1 : 1, cropState.flipV ? -1 : 1);
      octx.drawImage(cropState.img, -w / 2, -h / 2, w, h);
      var dataUrl = out.toDataURL('image/png');
      if (toBubbleImg) {
        petRequest('/api/pet/bubble-img-upload.json', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            action: 'upload',
            name: name,
            data: dataUrl
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.images)) {
              bubbleImgList = d.images;
              var newId = '';
              for (var i = bubbleImgList.length - 1; i >= 0; i--)
                if (!bubbleImgList[i].builtin) {
                  newId = bubbleImgList[i].id;
                  break;
                }
              if (cropTargetCb)
                try {
                  cropTargetCb(newId);
                } catch (err) {}
            } else
              try {
                dshwvToast('裁剪结果没能存进图片库', 'no');
              } catch (err) {}
          })
          .catch(function () {})
          .finally(function () {
            hideCropModal();
          });
        return;
      }
      petRequest(ROLE_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          name: name,
          image: dataUrl
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.roles)) {
            roleList = d.roles;
            renderRolePanel();
            var newest = null;
            for (var i = 0; i < roleList.length; i++)
              if (roleList[i].id !== 'default' && (!newest || roleList[i].createdAt > newest.createdAt))
                newest = roleList[i];
            if (newest) applyRole(newest.id, newest.name, roleUrl(newest.id));
          }
        })
        .catch(function () {})
        .finally(function () {
          hideCropModal();
        });
    } catch (err) {
      try {
        hideCropModal();
      } catch (err2) {}
    }
  }
  function hideCropModal() {
    hideEditor(cropMask);
    cropState = null;
    cropDrag = null;
    cropTarget = 'role';
    cropTargetCb = null;
  }
  var AUDIO_URL = '/api/pet/audio.json';
  var audioGroups = [];
  var audioFragments = [];
  var audioGroupPanelOpen = false;
  function loadAudio() {
    try {
      petRequest(AUDIO_URL, {
        cache: 'no-store'
      })
        .then(function (d) {
          if (!d || !d.ok) return;
          if (Array.isArray(d.groups)) audioGroups = d.groups;
          if (Array.isArray(d.fragments)) audioFragments = d.fragments;
          var exists = false;
          for (var i = 0; i < audioGroups.length; i++)
            if (audioGroups[i].id === soundSet) {
              exists = true;
              break;
            }
          if (!exists) setSoundSet('duck');
          else {
            setAudioBtnText(audioGroupName(soundSet));
            try {
              applySoundSet();
            } catch (err) {}
          }
          renderAudioGroupPanel();
        })
        .catch(function () {});
    } catch (err) {}
  }
  function audioGroupName(id) {
    for (var i = 0; i < audioGroups.length; i++) if (audioGroups[i].id === id) return audioGroups[i].name;
    return id === 'duck' ? '小黄鸭' : id === 'fx1' ? '音效1' : id;
  }
  function audioGroupSlotEmpty(id, slot) {
    try {
      for (var i = 0; i < audioGroups.length; i++) {
        var g = audioGroups[i];
        if (g && g.id === id) return g[slot] === '';
      }
    } catch (err) {}
    return false;
  }
  function toggleAudioGroupPanel() {
    if (audioGroupPanelOpen) {
      closeAudioGroupPanel();
      return;
    }
    try {
      renderAudioGroupPanel();
      var b = audioGroupBtn.getBoundingClientRect();
      var vp = viewport();
      var panelW = Math.max(200, Math.round(b.width));
      audioGroupPanel.style.width = panelW + 'px';
      audioGroupPanel.style.left = Math.max(4, Math.min(b.left, vp.w - panelW - 4)) + 'px';
      audioGroupPanel.style.top = b.bottom + 6 + 'px';
      audioGroupPanel.style.display = 'block';
      audioGroupPanel.classList.add('dshwv-audiolist-open');
      audioGroupPanelOpen = true;
    } catch (err) {}
  }
  function closeAudioGroupPanel() {
    audioGroupPanel.classList.remove('dshwv-audiolist-open');
    audioGroupPanel.style.display = 'none';
    audioGroupPanelOpen = false;
  }
  function renderAudioGroupPanel() {
    try {
      audioGroupPanel.innerHTML = '';
      audioGroups.forEach(function (g) {
        var item = document.createElement('div');
        item.className =
          'dshwv-audioitem' +
          ((openSoundSettingsPanel.active?.selected() || soundSet) === g.id ? ' dshwv-audioitem-cur' : '');
        var thumb = document.createElement('span');
        thumb.className = 'dshwv-audiothumb';
        thumb.textContent = '🎵';
        item.appendChild(thumb);
        var name = makeNameCell('dshwv-audioname', g.name);
        item.appendChild(name);
        if (g.preset) {
          var tag = document.createElement('span');
          tag.className = 'dshwv-audiopreset';
          tag.textContent = '预设';
          item.appendChild(tag);
        } else {
          var pin = document.createElement('button');
          pin.type = 'button';
          pin.className = 'dshwv-audiopin' + (g.pinned ? ' on' : '');
          pin.textContent = '📌';
          pin.title = g.pinned ? '取消置顶' : '置顶';
          pin.addEventListener('click', function (e) {
            e.stopPropagation();
            audioPinGroup(g.id, !g.pinned);
          });
          item.appendChild(pin);
          var del = document.createElement('button');
          del.type = 'button';
          del.className = 'dshwv-audiodel';
          del.textContent = '✕';
          del.title = '删除音效组';
          del.addEventListener('click', function (e) {
            e.stopPropagation();
            audioDeleteGroup(g.id);
          });
          item.appendChild(del);
        }
        item.addEventListener('click', function () {
          setSoundSet(g.id);
          closeAudioGroupPanel();
        });
        bindNameMarquee(item, name);
        audioGroupPanel.appendChild(item);
      });
    } catch (err) {}
  }
  function audioPinGroup(id, pinned) {
    try {
      petRequest(AUDIO_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          action: 'pin-group',
          id: id,
          pinned: pinned
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.groups)) {
            audioGroups = d.groups;
            renderAudioGroupPanel();
          }
        })
        .catch(function () {});
    } catch (err) {}
  }
  function audioDeleteGroup(id) {
    var g = null;
    for (var i = 0; i < audioGroups.length; i++)
      if (audioGroups[i].id === id) {
        g = audioGroups[i];
        break;
      }
    showConfirm('确定删除音效组「' + (g ? g.name : id) + '」吗？', function () {
      try {
        petRequest(AUDIO_URL, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            action: 'delete-group',
            id: id
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.groups)) {
              audioGroups = d.groups;
              renderAudioGroupPanel();
              if (soundSet === id) setSoundSet('duck');
            }
          })
          .catch(function () {});
      } catch (err) {}
    });
  }
  var editingAudioGroupId = null;
  var activeSlotPanel = null;
  var audioEditPressVal = 'ya1';
  var audioEditReleaseVal = 'ya2';
  function audioSlotName(id) {
    for (var i = 0; i < audioFragments.length; i++) if (audioFragments[i].id === id) return audioFragments[i].name;
    return id;
  }
  function audioSlotBtnText(btn, id) {
    try {
      var txt = audioSlotName(id);
      btn.style.opacity = txt ? '' : '.55';
      btn.textContent = txt || '留空·不发声';
      btn.title = '留空则该事件不发声;点击可选择音频片段';
    } catch (err) {}
    return btn;
  }
  function openAudioGroupEditor(group) {
    dshwLayerUp(audioEditMask, 2e4);
    editingAudioGroupId = group && group.id ? group.id : null;
    audioEditTitle.textContent = editingAudioGroupId ? '编辑音效组' : '新建音效组';
    audioEditName.value = group && group.name ? group.name : '';
    var isNewGroup = !(group && group.id);
    audioEditPressVal = group && typeof group.press === 'string' ? group.press : isNewGroup ? '' : 'ya1';
    audioEditReleaseVal = group && typeof group.release === 'string' ? group.release : isNewGroup ? '' : 'ya2';
    audioEditPressBtn.textContent = audioSlotName(audioEditPressVal);
    audioEditReleaseBtn.textContent = audioSlotName(audioEditReleaseVal);
    audioSlotBtnText(audioEditPressBtn, audioEditPressVal);
    audioSlotBtnText(audioEditReleaseBtn, audioEditReleaseVal);
    audioEditPreviewEnsure();
    showEditor(audioEditMask);
  }
  function toggleAudioSlotPanel(slot) {
    var btn = slot === 'press' ? audioEditPressBtn : audioEditReleaseBtn;
    var panel = slot === 'press' ? audioEditPressPanel : audioEditReleasePanel;
    if (activeSlotPanel === panel) {
      closeAudioSlotPanels();
      return;
    }
    closeAudioSlotPanels();
    activeSlotPanel = panel;
    panel.style.zIndex = String((parseInt(audioEditMask.style.zIndex, 10) || 2e4) + 1);
    renderAudioSlotPanel(slot);
    try {
      var b = btn.getBoundingClientRect();
      var vp = viewport();
      var panelW = Math.max(120, Math.round(b.width));
      panel.style.width = panelW + 'px';
      panel.style.left = Math.max(4, Math.min(b.left, vp.w - panelW - 4)) + 'px';
      panel.style.top = b.bottom + 4 + 'px';
      panel.style.display = 'block';
    } catch (err) {}
  }
  function closeAudioSlotPanels() {
    if (audioEditPressPanel) audioEditPressPanel.style.display = 'none';
    if (audioEditReleasePanel) audioEditReleasePanel.style.display = 'none';
    activeSlotPanel = null;
  }
  function renderAudioSlotPanel(slot) {
    try {
      var panel = slot === 'press' ? audioEditPressPanel : audioEditReleasePanel;
      var current = slot === 'press' ? audioEditPressVal : audioEditReleaseVal;
      panel.innerHTML = '';
      var emptyItem = document.createElement('div');
      emptyItem.className = 'dshwv-audioitem' + (!current ? ' dshwv-audioitem-cur' : '');
      var emptyIcon = document.createElement('span');
      emptyIcon.className = 'dshwv-audiothumb';
      emptyIcon.textContent = '🚫';
      emptyItem.appendChild(emptyIcon);
      var emptyName = makeNameCell('dshwv-audioname', '留空（不发声）');
      emptyItem.appendChild(emptyName);
      emptyItem.addEventListener('click', function () {
        if (slot === 'press') {
          audioEditPressVal = '';
          audioSlotBtnText(audioEditPressBtn, '');
        } else {
          audioEditReleaseVal = '';
          audioSlotBtnText(audioEditReleaseBtn, '');
        }
        audioEditPreviewEnsure(true);
        closeAudioSlotPanels();
      });
      bindNameMarquee(emptyItem, emptyName);
      panel.appendChild(emptyItem);
      audioFragments.forEach(function (f) {
        var item = document.createElement('div');
        item.className = 'dshwv-audioitem' + (current === f.id ? ' dshwv-audioitem-cur' : '');
        var thumb = document.createElement('span');
        thumb.className = 'dshwv-audiothumb';
        thumb.textContent = '🎵';
        item.appendChild(thumb);
        var name = makeNameCell('dshwv-audioname', f.name);
        item.appendChild(name);
        if (f.preset) {
          var tag = document.createElement('span');
          tag.className = 'dshwv-audiopreset';
          tag.textContent = '预设';
          item.appendChild(tag);
        } else {
          var del = document.createElement('button');
          del.type = 'button';
          del.className = 'dshwv-audiodel';
          del.textContent = '✕';
          del.title = '删除该音频';
          del.addEventListener('click', function (e) {
            e.stopPropagation();
            audioDeleteFragmentInSlot(slot, f.id);
          });
          item.appendChild(del);
        }
        item.addEventListener('click', function () {
          if (slot === 'press') {
            audioEditPressVal = f.id;
            audioSlotBtnText(audioEditPressBtn, f.id);
          } else {
            audioEditReleaseVal = f.id;
            audioSlotBtnText(audioEditReleaseBtn, f.id);
          }
          audioEditPreviewEnsure(true);
          closeAudioSlotPanels();
        });
        bindNameMarquee(item, name);
        panel.appendChild(item);
      });
    } catch (err) {}
  }
  function hideAudioEditor() {
    stopAudioEditPreview();
    hideEditor(audioEditMask);
    editingAudioGroupId = null;
    closeAudioSlotPanels();
  }
  var audioEditPreviewEl = null;
  var audioEditPreviewRelease = null;
  var audioEditPreviewReady = false;
  var audioEditPreviewPressing = false;
  var audioEditPreviewPressEnded = false;
  var audioEditPreviewReleasePlayed = false;
  function audioEditPreviewEnsure(force) {
    try {
      if (!force && audioEditPreviewReady) return true;
      var pressId = audioEditPressVal || '';
      var releaseId = audioEditReleaseVal || '';
      try {
        stopAudioEditPreview();
      } catch (err) {}
      try {
        if (audioEditPreviewEl) {
          audioEditPreviewEl.pause();
          audioEditPreviewEl = null;
        }
        if (audioEditPreviewRelease) {
          audioEditPreviewRelease.pause();
          audioEditPreviewRelease = null;
        }
      } catch (err) {}
      if (pressId) {
        audioEditPreviewEl = dshwvSound('/api/pet/audio-fragment?id=' + encodeURIComponent(pressId));
        audioEditPreviewEl.preload = 'auto';
        audioEditPreviewEl.volume = soundVol;
      }
      if (releaseId) {
        audioEditPreviewRelease = dshwvSound('/api/pet/audio-fragment?id=' + encodeURIComponent(releaseId));
        audioEditPreviewRelease.preload = 'auto';
        audioEditPreviewRelease.volume = soundVol;
      }
      dshwvWarm([
        pressId ? '/api/pet/audio-fragment?id=' + encodeURIComponent(pressId) : '',
        releaseId ? '/api/pet/audio-fragment?id=' + encodeURIComponent(releaseId) : ''
      ]);
      audioEditPreviewReady = true;
      return true;
    } catch (err) {
      return false;
    }
  }
  function audioEditPreviewDown() {
    try {
      stopAudioEditPreview();
      if (!audioEditPreviewEnsure()) return;
      audioEditPreviewPressing = true;
      audioEditPreviewPressEnded = false;
      audioEditPreviewReleasePlayed = false;
      if (!audioEditPreviewEl) {
        audioEditPreviewPressEnded = true;
        return;
      }
      audioEditPreviewEl.onended = function () {
        audioEditPreviewPressEnded = true;
        if (!audioEditPreviewPressing && !audioEditPreviewReleasePlayed) audioEditPreviewPlayRelease();
      };
      var p = audioEditPreviewEl.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    } catch (err) {}
  }
  function audioEditPreviewUp() {
    try {
      if (!audioEditPreviewPressing) return;
      audioEditPreviewPressing = false;
      if (!audioEditPreviewEl) {
        audioEditPreviewPlayRelease();
        return;
      }
      if (audioEditPreviewPressEnded) {
        audioEditPreviewPlayRelease();
        return;
      }
      var durKnown = false;
      var remainSec = 0;
      try {
        var dur = audioEditPreviewEl ? audioEditPreviewEl.duration : 0;
        if (isFinite(dur) && dur > 0) {
          durKnown = true;
          remainSec = Math.max(0, dur - audioEditPreviewEl.currentTime);
        }
      } catch (err) {}
      if (durKnown) {
        audioEditPreviewPlayRelease(Math.max(0, remainSec - RELEASE_LEAD_MS / 1e3));
        return;
      }
    } catch (err) {}
  }
  function audioEditPreviewPlayRelease(delaySec) {
    try {
      if (audioEditPreviewReleasePlayed || !audioEditPreviewRelease) return;
      audioEditPreviewReleasePlayed = true;
      audioEditPreviewRelease.currentTime = 0;
      if (delaySec > 0 && typeof audioEditPreviewRelease.playAt === 'function') {
        audioEditPreviewRelease.playAt(delaySec);
        return;
      }
      var p = audioEditPreviewRelease.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    } catch (err) {}
  }
  function stopAudioEditPreview() {
    try {
      if (audioEditPreviewEl) {
        audioEditPreviewEl.pause();
        audioEditPreviewEl.currentTime = 0;
      }
      if (audioEditPreviewRelease) {
        audioEditPreviewRelease.pause();
        audioEditPreviewRelease.currentTime = 0;
      }
      audioEditPreviewPressing = false;
      audioEditPreviewPressEnded = false;
      audioEditPreviewReleasePlayed = false;
    } catch (err) {}
  }
  function saveAudioGroup() {
    try {
      stopAudioEditPreview();
      var name = (audioEditName.value || '').trim().slice(0, 20);
      if (!name) {
        audioEditName.focus();
        return;
      }
      petRequest(AUDIO_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          action: 'save-group',
          id: editingAudioGroupId || '',
          name: name,
          press: audioEditPressVal || '',
          release: audioEditReleaseVal || ''
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.groups)) {
            audioGroups = d.groups;
            renderAudioGroupPanel();
            if (!editingAudioGroupId) {
              var newest = d.groups
                .filter(function (x) {
                  return !x.preset;
                })
                .sort(function (a, b) {
                  return (b.pinnedAt || 0) - (a.pinnedAt || 0);
                })[0];
              if (newest) setSoundSet(newest.id);
            } else if (soundSet === editingAudioGroupId)
              try {
                applySoundSet();
              } catch (err) {}
            hideAudioEditor();
            if (resMaskEl && editorOpen(resMaskEl)) resManagerRender();
          }
        })
        .catch(function () {});
    } catch (err) {}
  }
  var audioCropFileInput = document.createElement('input');
  audioCropFileInput.type = 'file';
  audioCropFileInput.accept = 'audio/*';
  audioCropFileInput.style.display = 'none';
  dshwBodyAppend(audioCropFileInput);
  var audioCropTarget = null;
  var audioCropCtx = null;
  var audioCropBuffer = null;
  var audioCropZoom = 1;
  var audioCropOffset = 0;
  audioEditPressImport.addEventListener('click', function () {
    audioCropTarget = 'press';
    audioCropFileInput.click();
  });
  audioEditReleaseImport.addEventListener('click', function () {
    audioCropTarget = 'release';
    audioCropFileInput.click();
  });
  audioCropFileInput.addEventListener('change', function () {
    var f = audioCropFileInput.files && audioCropFileInput.files[0];
    audioCropFileInput.value = '';
    if (!f) return;
    var reader = new FileReader();
    reader.onload = function () {
      openAudioCrop(reader.result, f.name);
    };
    reader.readAsArrayBuffer(f);
  });
  function openAudioCrop(arrayBuf, fileName) {
    try {
      (fileName || '音频片段').replace(/.[^.]+$/, '');
      audioCropZoom = 1;
      audioCropOffset = 0;
      stopAudioCropPreview();
      if (!audioCropCtx)
        try {
          audioCropCtx = new (window.AudioContext || window.webkitAudioContext)();
        } catch (err) {
          audioCropCtx = null;
        }
      if (!audioCropCtx) {
        showConfirm('当前浏览器不支持音频解码', null, '知道了');
        return;
      }
      audioCropCtx.decodeAudioData(
        arrayBuf,
        function (buf) {
          audioCropBuffer = buf;
          audioCropStart.value = '0';
          audioCropEnd.value = '100';
          audioCropStartNum.max = buf.duration.toFixed(3);
          audioCropEndNum.max = buf.duration.toFixed(3);
          audioCropZoomRange.value = '1';
          audioCropZoomNum.value = '1';
          drawAudioCrop();
          try {
            audioCropName.value = '';
          } catch (err) {}
          updateAudioCropOkState();
          dshwLayerUp(audioCropMask, 20500);
          showEditor(audioCropMask);
        },
        function () {
          showConfirm('音频解码失败', null, '知道了');
        }
      );
    } catch (err) {}
  }
  function audioCropRange() {
    var b = audioCropBuffer;
    if (!b) return null;
    var s = Number(audioCropStart.value) / 100;
    var e = Number(audioCropEnd.value) / 100;
    if (e < s) {
      var t = s;
      s = e;
      e = t;
    }
    return {
      start: b.duration * s,
      end: b.duration * e,
      s: s,
      e: e
    };
  }
  function onAudioCropWheel(e) {
    if (!audioCropBuffer) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    var maxOff = Math.max(0, 1 - 1 / audioCropZoom);
    if (maxOff <= 0) return;
    var dx = (e.deltaY || 0) + (e.deltaX || 0);
    if (dx === 0) return;
    var move = dx / audioCropCanvas.width / audioCropZoom;
    audioCropOffset = Math.min(maxOff, Math.max(0, audioCropOffset + move));
    drawAudioCrop();
  }
  function drawAudioCrop(skipSync) {
    try {
      if (!audioCropBuffer) return;
      var r = audioCropRange();
      audioCropTime.textContent =
        r.start.toFixed(1) +
        's – ' +
        r.end.toFixed(1) +
        's（共 ' +
        audioCropBuffer.duration.toFixed(1) +
        's，缩放 x' +
        audioCropZoom.toFixed(1) +
        '）';
      var ctx = audioCropCanvas.getContext('2d');
      var W = audioCropCanvas.width,
        H = audioCropCanvas.height;
      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = '#fff8ed';
      ctx.fillRect(0, 0, W, H);
      var ch = audioCropBuffer.getChannelData(0);
      var totalLen = ch.length;
      var viewStart = audioCropOffset;
      var viewSpan = 1 / audioCropZoom;
      ctx.strokeStyle = '#76594f';
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (var x = 0; x < W; x++) {
        var g0 = viewStart + (x / W) * viewSpan;
        var g1 = viewStart + ((x + 1) / W) * viewSpan;
        var i0 = Math.max(0, Math.floor(g0 * totalLen));
        var i1 = Math.max(i0 + 1, Math.min(totalLen - 1, Math.ceil(g1 * totalLen)));
        var mn = 0,
          mx = 0;
        for (var i = i0; i < i1; i++) {
          var v = ch[i];
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        }
        var yTop = H / 2 - (mx * H) / 2;
        var yBot = H / 2 - (mn * H) / 2;
        ctx.moveTo(x, yTop);
        ctx.lineTo(x, yBot);
      }
      ctx.stroke();
      var vx0 = ((r.s - viewStart) / viewSpan) * W;
      var vx1 = ((r.e - viewStart) / viewSpan) * W;
      var drawX0 = Math.max(0, vx0);
      var drawX1 = Math.min(W, vx1);
      if (drawX1 > drawX0) {
        ctx.fillStyle = 'rgba(108,73,63,.25)';
        ctx.fillRect(drawX0, 0, drawX1 - drawX0, H);
        ctx.strokeStyle = '#503735';
        ctx.lineWidth = 2;
        ctx.strokeRect(drawX0 + 0.5, 0.5, drawX1 - drawX0, H - 1);
      }
      ctx.strokeStyle = 'rgba(108,73,63,.3)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, H - 1);
      ctx.lineTo(W, H - 1);
      ctx.stroke();
      if (!skipSync) {
        audioCropStartNum.value = r.start.toFixed(3);
        audioCropEndNum.value = r.end.toFixed(3);
        audioCropZoomRange.value = String(audioCropZoom);
        audioCropZoomNum.value = String(Math.round(audioCropZoom * 100) / 100);
      }
      try {
        var trackW = audioCropDual.clientWidth || 200;
        var usable = Math.max(1, trackW - 8);
        audioCropDualStart.style.left = 4 + r.s * usable + 'px';
        audioCropDualEnd.style.left = 4 + r.e * usable + 'px';
        audioCropDualFill.style.left = 4 + r.s * usable + 'px';
        audioCropDualFill.style.width = Math.max(0, (r.e - r.s) * usable) + 'px';
      } catch (err) {}
    } catch (err) {}
  }
  function onAudioCropStartInput() {
    syncAudioCropStartNum();
    drawAudioCrop();
  }
  function syncAudioCropStartNum() {
    var b = audioCropBuffer;
    if (!b) return;
    audioCropStartNum.value = ((b.duration * Number(audioCropStart.value)) / 100).toFixed(3);
  }
  function onAudioCropEndInput() {
    syncAudioCropEndNum();
    drawAudioCrop();
  }
  function syncAudioCropEndNum() {
    var b = audioCropBuffer;
    if (!b) return;
    audioCropEndNum.value = ((b.duration * Number(audioCropEnd.value)) / 100).toFixed(3);
  }
  function onAudioCropStartNumInput() {
    var b = audioCropBuffer;
    if (!b) return;
    var v = Number(audioCropStartNum.value);
    if (!isFinite(v)) return;
    v = Math.min(Math.max(0, v), b.duration);
    var endSec = (b.duration * Number(audioCropEnd.value)) / 100;
    if (v > endSec - 0.001) v = Math.max(0, endSec - 0.001);
    audioCropStart.value = String((v / b.duration) * 100);
    drawAudioCrop(true);
  }
  function onAudioCropStartNumChange() {
    var b = audioCropBuffer;
    if (!b) return;
    var v = Number(audioCropStartNum.value);
    if (!isFinite(v)) v = 0;
    v = Math.min(Math.max(0, v), b.duration);
    var endSec = (b.duration * Number(audioCropEnd.value)) / 100;
    if (v > endSec - 0.001) v = Math.max(0, endSec - 0.001);
    audioCropStart.value = String((v / b.duration) * 100);
    drawAudioCrop();
  }
  function onAudioCropEndNumInput() {
    var b = audioCropBuffer;
    if (!b) return;
    var v = Number(audioCropEndNum.value);
    if (!isFinite(v)) return;
    v = Math.min(Math.max(0, v), b.duration);
    var startSec = (b.duration * Number(audioCropStart.value)) / 100;
    if (v < startSec + 0.001) v = Math.min(b.duration, startSec + 0.001);
    audioCropEnd.value = String((v / b.duration) * 100);
    drawAudioCrop(true);
  }
  function onAudioCropEndNumChange() {
    var b = audioCropBuffer;
    if (!b) return;
    var v = Number(audioCropEndNum.value);
    if (!isFinite(v)) v = b.duration;
    v = Math.min(Math.max(0, v), b.duration);
    var startSec = (b.duration * Number(audioCropStart.value)) / 100;
    if (v < startSec + 0.001) v = Math.min(b.duration, startSec + 0.001);
    audioCropEnd.value = String((v / b.duration) * 100);
    drawAudioCrop();
  }
  function applyAudioCropZoom(v, skipSync) {
    if (!audioCropBuffer) return;
    var next = Number(v);
    if (!isFinite(next) || next < 1) next = 1;
    if (next > 50) next = 50;
    var r = audioCropRange();
    var mid = (r.s + r.e) / 2;
    var viewSpan = 1 / audioCropZoom;
    var midInView = viewSpan > 0 ? (mid - audioCropOffset) / viewSpan : 0.5;
    audioCropZoom = next;
    var newSpan = 1 / audioCropZoom;
    audioCropOffset = mid - midInView * newSpan;
    audioCropOffset = Math.min(1 - 1 / audioCropZoom, Math.max(0, audioCropOffset));
    audioCropZoomRange.value = String(audioCropZoom);
    audioCropZoomNum.value = String(Math.round(audioCropZoom * 100) / 100);
    drawAudioCrop(skipSync);
  }
  function onAudioCropZoomInput() {
    applyAudioCropZoom(audioCropZoomRange.value);
  }
  function onAudioCropZoomNumInput() {
    var v = Number(audioCropZoomNum.value);
    if (!isFinite(v) || v < 1) return;
    if (v > 50) return;
    applyAudioCropZoom(v, true);
  }
  function onAudioCropZoomNumChange() {
    applyAudioCropZoom(audioCropZoomNum.value);
  }
  var audioCropSelDrag = null;
  function onAudioCropSelDown(e) {
    if (!audioCropBuffer) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    var rect = audioCropCanvas.getBoundingClientRect();
    var W = audioCropCanvas.width;
    var globalRatio = audioCropOffset + ((e.clientX - rect.left) / W) * (1 / audioCropZoom);
    globalRatio = Math.min(1, Math.max(0, globalRatio));
    audioCropSelDrag = {
      startRatio: globalRatio,
      moved: false
    };
    audioCropStart.value = String(globalRatio * 100);
    syncAudioCropStartNum();
    drawAudioCrop();
  }
  function onAudioCropSelMove(e) {
    if (!audioCropSelDrag || !audioCropBuffer) return;
    var rect = audioCropCanvas.getBoundingClientRect();
    var W = audioCropCanvas.width;
    var globalRatio = audioCropOffset + ((e.clientX - rect.left) / W) * (1 / audioCropZoom);
    globalRatio = Math.min(1, Math.max(0, globalRatio));
    if (Math.abs(globalRatio - audioCropSelDrag.startRatio) > 0.002) audioCropSelDrag.moved = true;
    if (audioCropSelDrag.moved) {
      var s = Math.min(audioCropSelDrag.startRatio, globalRatio);
      var en = Math.max(audioCropSelDrag.startRatio, globalRatio);
      audioCropStart.value = String(s * 100);
      audioCropEnd.value = String(en * 100);
      syncAudioCropStartNum();
      syncAudioCropEndNum();
      drawAudioCrop();
    }
  }
  function onAudioCropSelUp() {
    audioCropSelDrag = null;
  }
  var audioCropDualDrag = null;
  function onAudioCropDualDown(e) {
    if (!audioCropBuffer) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    var ratio = audioCropDualRatio(e);
    var startV = Number(audioCropStart.value) / 100;
    var endV = Number(audioCropEnd.value) / 100;
    var dStart = Math.abs(ratio - startV);
    var dEnd = Math.abs(ratio - endV);
    audioCropDualDrag = {
      side: dStart <= dEnd ? 'start' : 'end'
    };
    audioCropDualMoveTo(ratio);
  }
  function onAudioCropDualMove(e) {
    if (!audioCropDualDrag || !audioCropBuffer) return;
    audioCropDualMoveTo(audioCropDualRatio(e));
  }
  function audioCropDualRatio(e) {
    var rect = audioCropDual.getBoundingClientRect();
    var usable = Math.max(1, rect.width - 8);
    var ratio = (e.clientX - rect.left - 4) / usable;
    return Math.min(1, Math.max(0, ratio));
  }
  function audioCropDualMoveTo(ratio) {
    if (!audioCropDualDrag) return;
    var startV = Number(audioCropStart.value) / 100;
    var endV = Number(audioCropEnd.value) / 100;
    if (audioCropDualDrag.side === 'start') {
      if (ratio >= endV) ratio = Math.max(0, endV - 1e-4);
      audioCropStart.value = String(ratio * 100);
      syncAudioCropStartNum();
    } else {
      if (ratio <= startV) ratio = Math.min(1, startV + 1e-4);
      audioCropEnd.value = String(ratio * 100);
      syncAudioCropEndNum();
    }
    drawAudioCrop();
  }
  function onAudioCropDualUp() {
    audioCropDualDrag = null;
  }
  function hideAudioCrop() {
    stopAudioCropPreview();
    hideEditor(audioCropMask);
    audioCropBuffer = null;
    audioCropTarget = null;
    try {
      if (audioCropCtx) audioCropCtx.close();
    } catch (err) {}
    audioCropCtx = null;
    try {
      audioCropName.value = '';
    } catch (err) {}
    updateAudioCropOkState();
  }
  var audioCropPreviewNode = null;
  function stopAudioCropPreview() {
    try {
      if (audioCropPreviewNode) {
        audioCropPreviewNode.stop();
        audioCropPreviewNode.disconnect();
        audioCropPreviewNode = null;
      }
    } catch (err) {}
  }
  function previewAudioCrop() {
    try {
      if (!audioCropBuffer || !audioCropCtx) return;
      stopAudioCropPreview();
      var r = audioCropRange();
      var len = Math.floor((r.end - r.start) * audioCropBuffer.sampleRate);
      if (len < 1) return;
      var slice = audioCropCtx.createBuffer(audioCropBuffer.numberOfChannels, len, audioCropBuffer.sampleRate);
      for (var c = 0; c < audioCropBuffer.numberOfChannels; c++) {
        var src = audioCropBuffer.getChannelData(c);
        var dst = slice.getChannelData(c);
        var off = Math.floor(r.start * audioCropBuffer.sampleRate);
        for (var i = 0; i < len; i++) dst[i] = src[off + i] || 0;
      }
      var srcNode = audioCropCtx.createBufferSource();
      srcNode.buffer = slice;
      srcNode.connect(audioCropCtx.destination);
      audioCropPreviewNode = srcNode;
      srcNode.onended = function () {
        if (audioCropPreviewNode === srcNode) audioCropPreviewNode = null;
      };
      srcNode.start();
    } catch (err) {}
  }
  function encodeWav(buffer) {
    var numCh = buffer.numberOfChannels;
    var sampleRate = buffer.sampleRate;
    var len = buffer.length;
    var bytesPerSample = 2;
    var blockAlign = numCh * bytesPerSample;
    var dataSize = len * blockAlign;
    var ab = new ArrayBuffer(44 + dataSize);
    var dv = new DataView(ab);
    function writeStr(offset, s) {
      for (var i = 0; i < s.length; i++) dv.setUint8(offset + i, s.charCodeAt(i));
    }
    writeStr(0, 'RIFF');
    dv.setUint32(4, 36 + dataSize, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    dv.setUint32(16, 16, true);
    dv.setUint16(20, 1, true);
    dv.setUint16(22, numCh, true);
    dv.setUint32(24, sampleRate, true);
    dv.setUint32(28, sampleRate * blockAlign, true);
    dv.setUint16(32, blockAlign, true);
    dv.setUint16(34, 16, true);
    writeStr(36, 'data');
    dv.setUint32(40, dataSize, true);
    var offset = 44;
    for (var i = 0; i < len; i++)
      for (var c = 0; c < numCh; c++) {
        var v = buffer.getChannelData(c)[i];
        var s = Math.max(-1, Math.min(1, v));
        dv.setInt16(offset, s < 0 ? s * 32768 : s * 32767, true);
        offset += 2;
      }
    return new Blob([ab], {
      type: 'audio/wav'
    });
  }
  function confirmAudioCrop() {
    try {
      if (!audioCropBuffer) return;
      stopAudioCropPreview();
      var fragName = String(audioCropName.value || '').trim();
      if (!fragName) {
        try {
          audioCropName.style.borderColor = '#e0433f';
          audioCropName.style.boxShadow = '0 0 0 2px rgba(224,67,63,.25)';
          audioCropName.focus();
          setTimeout(function () {
            audioCropName.style.borderColor = 'rgba(108,73,63,.4)';
            audioCropName.style.boxShadow = 'none';
          }, 1200);
        } catch (err) {}
        return;
      }
      var r = audioCropRange();
      var len = Math.floor((r.end - r.start) * audioCropBuffer.sampleRate);
      if (len < 1) {
        showConfirm('所选片段为空', null, '知道了');
        return;
      }
      var slice = audioCropCtx.createBuffer(audioCropBuffer.numberOfChannels, len, audioCropBuffer.sampleRate);
      for (var c = 0; c < audioCropBuffer.numberOfChannels; c++) {
        var src = audioCropBuffer.getChannelData(c);
        var dst = slice.getChannelData(c);
        var off = Math.floor(r.start * audioCropBuffer.sampleRate);
        for (var i = 0; i < len; i++) dst[i] = src[off + i] || 0;
      }
      var blob = encodeWav(slice);
      var reader = new FileReader();
      reader.onload = function () {
        uploadAudioFragment(reader.result, fragName, function (ok) {
          if (ok) {
            if (audioCropTarget === 'press') {
              audioEditPressVal = lastUploadedFragmentId || audioEditPressVal;
              audioSlotBtnText(audioEditPressBtn, audioEditPressVal);
            } else if (audioCropTarget === 'release') {
              audioEditReleaseVal = lastUploadedFragmentId || audioEditReleaseVal;
              audioSlotBtnText(audioEditReleaseBtn, audioEditReleaseVal);
            }
            var wasResImport = audioCropTarget === '__library__';
            audioEditPreviewEnsure(true);
            hideAudioCrop();
            if (wasResImport)
              try {
                openResManager();
              } catch (err) {}
          }
        });
      };
      reader.readAsDataURL(blob);
    } catch (err) {}
  }
  var lastUploadedFragmentId = null;
  function uploadAudioFragment(dataUrl, name, cb) {
    try {
      petRequest(AUDIO_URL, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          action: 'upload-fragment',
          name: name,
          audio: dataUrl
        })
      })
        .then(function (d) {
          if (d && d.ok && Array.isArray(d.fragments)) {
            audioFragments = d.fragments;
            lastUploadedFragmentId = d.id || null;
            if (cb) cb(true);
          } else if (cb) cb(false);
        })
        .catch(function () {
          if (cb) cb(false);
        });
    } catch (err) {
      if (cb) cb(false);
    }
  }
  function audioDeleteFragmentInSlot(slot, id) {
    if (!id) return;
    var f = null;
    for (var i = 0; i < audioFragments.length; i++)
      if (audioFragments[i].id === id) {
        f = audioFragments[i];
        break;
      }
    if (!f || f.preset) return;
    showConfirm('确定删除音频「' + f.name + '」吗？', function () {
      try {
        petRequest(AUDIO_URL, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            action: 'delete-fragment',
            id: id
          })
        })
          .then(function (d) {
            if (d && d.ok && Array.isArray(d.fragments)) {
              audioFragments = d.fragments;
              if (Array.isArray(d.groups)) audioGroups = d.groups;
              if (slot === 'press' && audioEditPressVal === id) {
                audioEditPressVal = 'ya1';
                audioSlotBtnText(audioEditPressBtn, 'ya1');
              }
              if (slot === 'release' && audioEditReleaseVal === id) {
                audioEditReleaseVal = 'ya2';
                audioSlotBtnText(audioEditReleaseBtn, 'ya2');
              }
              audioEditPreviewEnsure(true);
              renderAudioGroupPanel();
              if (activeSlotPanel) renderAudioSlotPanel(slot);
            }
          })
          .catch(function () {});
      } catch (err) {}
    });
  }
  audioEditPressBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    toggleAudioSlotPanel('press');
  });
  audioEditReleaseBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    toggleAudioSlotPanel('release');
  });
  var hitCanvas = null;
  var hitReady = false;
  var hitFailed = false;
  function setupHitTest(url) {
    try {
      hitCanvas = document.createElement('canvas');
      hitCanvas.width = 610;
      hitCanvas.height = 610;
      hitReady = false;
      hitFailed = false;
      var probe = new Image();
      probe.onload = function () {
        try {
          var ctx = hitCanvas.getContext('2d');
          var iw = probe.width || 610;
          var ih = probe.height || 610;
          var scale = Math.min(610 / iw, 610 / ih);
          var dw = iw * scale;
          var dh = ih * scale;
          var dx = 610 - dw;
          var dy = 610 - dh;
          ctx.drawImage(probe, dx, dy, dw, dh);
          var opaque = 0;
          for (var gy = 0; gy < 6; gy++)
            for (var gx = 0; gx < 6; gx++) {
              var px = Math.min(609, Math.floor(dx + (dw * (gx + 0.5)) / 6));
              var py = Math.min(609, Math.floor(dy + (dh * (gy + 0.5)) / 6));
              if (ctx.getImageData(px, py, 1, 1).data[3] > 10) opaque++;
            }
          if (!opaque) {
            hitReady = false;
            hitFailed = true;
            applyHitClip('');
            return;
          }
          hitReady = true;
          applyHitClip(buildHitClipPath());
        } catch (err) {
          hitFailed = true;
          applyHitClip('');
        }
      };
      probe.onerror = function () {
        hitFailed = true;
        applyHitClip('');
      };
      probe.src = url || IMG_URL;
    } catch (err) {}
  }
  function whaleRectHit(e) {
    try {
      var fr = img.getBoundingClientRect();
      if (!fr || fr.width <= 0 || fr.height <= 0) return false;
      return e.clientX >= fr.left && e.clientX <= fr.right && e.clientY >= fr.top && e.clientY <= fr.bottom;
    } catch (err) {
      return false;
    }
  }
  function applyHitClip(clip) {
    try {
      img.style.clipPath = clip || '';
      img.style.webkitClipPath = clip || '';
    } catch (err) {}
  }
  function convexHull(pts) {
    try {
      var p = pts.slice().sort(function (a, b) {
        return a[0] - b[0] || a[1] - b[1];
      });
      if (p.length < 3) return null;
      var cross = function (o, a, b) {
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
      };
      var i,
        lower = [],
        upper = [];
      for (i = 0; i < p.length; i++) {
        while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p[i]) <= 0) lower.pop();
        lower.push(p[i]);
      }
      for (i = p.length - 1; i >= 0; i--) {
        while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p[i]) <= 0) upper.pop();
        upper.push(p[i]);
      }
      lower.pop();
      upper.pop();
      return lower.concat(upper);
    } catch (err) {
      return null;
    }
  }
  function buildHitClipPath() {
    try {
      var c = hitCanvas && hitCanvas.getContext ? hitCanvas.getContext('2d') : null;
      if (!c) return '';
      var data = c.getImageData(0, 0, 610, 610).data;
      var pts = [];
      for (var y = 0; y < 610; y++) {
        var l = -1,
          r = -1;
        var base = y * 610 * 4;
        for (var x = 0; x < 610; x++)
          if (data[base + x * 4 + 3] > 10) {
            if (l < 0) l = x;
            r = x;
          }
        if (l >= 0) {
          pts.push([l, y]);
          pts.push([r, y]);
        }
      }
      if (pts.length < 8) return '';
      var hull = convexHull(pts);
      if (!hull || hull.length < 3) return '';
      var parts = [];
      for (var k = 0; k < hull.length; k++)
        parts.push(((hull[k][0] / 610) * 100).toFixed(2) + '% ' + ((hull[k][1] / 610) * 100).toFixed(2) + '%');
      return 'polygon(' + parts.join(', ') + ')';
    } catch (err) {
      return '';
    }
  }
  function isWhaleHit(e) {
    if (!hitCanvas || !hitReady) {
      if (!hitFailed) return false;
      return whaleRectHit(e);
    }
    try {
      var r = img.getBoundingClientRect();
      if (!r || r.width <= 0 || r.height <= 0) return false;
      var lx = ((e.clientX - r.left) / r.width) * 610;
      var ly = ((e.clientY - r.top) / r.height) * 610;
      if (lx < 0 || ly < 0 || lx >= 610 || ly >= 610) return false;
      if (state.flip) lx = 610 - lx;
      var data;
      try {
        data = hitCanvas.getContext('2d').getImageData(Math.floor(lx), Math.floor(ly), 1, 1).data;
      } catch (err) {
        hitReady = false;
        hitFailed = true;
        return whaleRectHit(e);
      }
      return data[3] > 10;
    } catch (err) {
      return false;
    }
  }
  function onDocPointerDown(e) {
    if (e.target && e.target.closest) {
      if (e.target.closest('.dshwv-pop') || e.target.closest('.dshwv-menu-controls')) return;
      if (
        e.target.closest('.dshwv-rolelist') ||
        e.target.closest('.dshwv-audiolist') ||
        e.target.closest('.dshwv-cropmask') ||
        e.target.closest('.dshwv-confirmmask') ||
        e.target.closest('.dshwv-audiomask') ||
        e.target.closest('.dshwv-snapmask') ||
        e.target.closest('.dshwv-bubmask') ||
        e.target.closest('.dshwv-framemask') ||
        e.target.closest('.dshwv-qedit') ||
        e.target.closest('.dshwv-usagepanel') ||
        e.target.closest('.dshwv-usage-mask') ||
        e.target.closest('.dshwv-resmask') ||
        e.target.closest('.dshwv-custmenu') ||
        e.target.closest('.dshwv-custbtn')
      )
        return;
      if (
        e.target.closest('.dshwv-rolebtn') ||
        e.target.closest('.dshwv-audiobtn') ||
        e.target.closest('.dshwv-roleimport') ||
        e.target.closest('.dshwv-audioimport')
      )
        return;
      if (e.target.closest('.dshwv-menu')) {
        closeRolePanel();
        closeAudioGroupPanel();
        return;
      }
    }
    var rightMouse = e.pointerType === 'mouse' && e.button !== 0;
    if (menuOpen && !rightMouse) {
      closeMenu();
      return;
    }
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    if (!isWhaleHit(e)) return;
    if (drag && drag.active) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
    var vp = viewport();
    var rect = root.getBoundingClientRect();
    drag = {
      active: true,
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      origLeft: rect.left,
      origTop: rect.top,
      w: rect.width,
      h: rect.height,
      moved: false,
      vp: vp
    };
    root.classList.add('dshwv-dragging');
    pressDown();
    setWidgetCursor('grabbing');
    pointerListeners = lifetime.listenerScope();
    var dragOptions = {capture:true, signal:pointerListeners.signal};
    document.addEventListener('pointermove', onDocPointerMove, dragOptions);
    document.addEventListener('pointerup', onDocPointerUp, dragOptions);
    document.addEventListener('pointercancel', onDocPointerCancel, dragOptions);
    document.addEventListener('lostpointercapture', onDocPointerCancel, dragOptions);
    window.addEventListener('blur', () => endDrag(null,false,true), dragOptions);
  }
  function onDocPointerMove(e) {
    if (!drag || !drag.active || drag.pointerId !== e.pointerId) return;
    var dx = e.clientX - drag.startX;
    var dy = e.clientY - drag.startY;
    if (dx * dx + dy * dy >= CLICK_SQ) drag.moved = true;
    state.left = clamp(drag.origLeft + dx, 0, Math.max(0, drag.vp.w - drag.w));
    state.top = clampWidgetTop(drag.origTop + dy, Math.max(0, drag.vp.h - drag.h));
    express();
  }
  function onDocPointerUp(e) {
    if (!drag || drag.pointerId !== e.pointerId) return;
    try {
      if (isWhaleHit(e)) {
        e.preventDefault();
        e.stopPropagation();
      }
    } catch (err) {}
    endDrag(e, true);
  }
  function onDocPointerCancel(e) {
    if (!drag || drag.pointerId !== e.pointerId) return;
    endDrag(e, false, true);
  }
  function onDocClickStopper(e) {
    if (e.target && e.target.closest)
      if (
        e.target.closest('.dshwv-pop') ||
        e.target.closest('.dshwv-menu') ||
        e.target.closest('.dshwv-menu-controls') ||
        e.target.closest('.dshwv-rolelist') ||
        e.target.closest('.dshwv-cropmask') ||
        e.target.closest('.dshwv-confirmmask') ||
        e.target.closest('.dshwv-audiolist') ||
        e.target.closest('.dshwv-audiomask') ||
        e.target.closest('.dshwv-snapmask') ||
        e.target.closest('.dshwv-bubmask') ||
        e.target.closest('.dshwv-framemask') ||
        e.target.closest('.dshwv-qedit') ||
        e.target.closest('.dshwv-usagepanel') ||
        e.target.closest('.dshwv-usage-mask') ||
        e.target.closest('.dshwv-resmask') ||
        e.target.closest('.dshwv-custmenu') ||
        e.target.closest('.dshwv-custbtn')
      )
        return;
    if (!isWhaleHit(e)) return;
    try {
      e.preventDefault();
      e.stopPropagation();
    } catch (err) {}
  }
  function onDocContextMenu(e) {
    try {
      if (!menuBtnHide) return;
      if (touchDrag || (touchEndedAt > 0 && Date.now() - touchEndedAt < 1500) || longPressRecent()) {
        e.preventDefault();
        return;
      }
      if (e.target && e.target.closest)
        if (
          e.target.closest('.dshwv-pop') ||
          e.target.closest('.dshwv-menu') ||
          e.target.closest('.dshwv-menu-controls') ||
          e.target.closest('.dshwv-rolelist') ||
          e.target.closest('.dshwv-audiolist') ||
          e.target.closest('.dshwv-cropmask') ||
          e.target.closest('.dshwv-confirmmask') ||
          e.target.closest('.dshwv-audiomask') ||
          e.target.closest('.dshwv-snapmask') ||
          e.target.closest('.dshwv-bubmask') ||
          e.target.closest('.dshwv-framemask') ||
          e.target.closest('.dshwv-qedit') ||
          e.target.closest('.dshwv-usagepanel') ||
          e.target.closest('.dshwv-usage-mask') ||
          e.target.closest('.dshwv-resmask') ||
          e.target.closest('.dshwv-custmenu') ||
          e.target.closest('.dshwv-custbtn')
        )
          return;
      if (!isWhaleHit(e)) return;
      e.preventDefault();
      toggleMenu();
    } catch (err) {}
  }
  lifetime.listen(document, 'pointerdown', onDocPointerDown, true);
  lifetime.listen(document, 'click', onDocClickStopper, true);
  lifetime.listen(document, 'contextmenu', onDocContextMenu, true);
  function widgetUiHit(target) {
    if (!target || !target.closest) return false;
    return !!(
      target.closest('.dshwv-pop') ||
      target.closest('.dshwv-menu') ||
      target.closest('.dshwv-menu-controls') ||
      target.closest('.dshwv-rolelist') ||
      target.closest('.dshwv-audiolist') ||
      target.closest('.dshwv-cropmask') ||
      target.closest('.dshwv-confirmmask') ||
      target.closest('.dshwv-audiomask') ||
      target.closest('.dshwv-snapmask') ||
      target.closest('.dshwv-bubmask') ||
      target.closest('.dshwv-framemask') ||
      target.closest('.dshwv-qedit') ||
      target.closest('.dshwv-usagepanel') ||
      target.closest('.dshwv-usage-mask') ||
      target.closest('.dshwv-resmask') ||
      target.closest('.dshwv-custmenu') ||
      target.closest('.dshwv-custbtn') ||
      target.closest('.dshwv-rolebtn') ||
      target.closest('.dshwv-audiobtn') ||
      target.closest('.dshwv-roleimport') ||
      target.closest('.dshwv-audioimport')
    );
  }
  var touchDrag = null;
  var TOUCH_LONG_PRESS_MS = 1500;
  var TOUCH_LONG_PRESS_SLOP = 10;
  var touchStartPt = null;
  var touchNowPt = null;
  var touchLongPressTimer = null;
  var longPressFiredAt = 0;
  var touchEndedAt = 0;
  function longPressRecent() {
    return longPressFiredAt > 0 && Date.now() - longPressFiredAt < 800;
  }
  function cancelTouchLongPress() {
    if (touchLongPressTimer) {
      clearTimeout(touchLongPressTimer);
      touchLongPressTimer = null;
    }
  }
  function fireTouchLongPressMenu() {
    cancelTouchLongPress();
    longPressFiredAt = Date.now();
    try {
      if (navigator && navigator.vibrate) navigator.vibrate(10);
    } catch (err) {}
    try {
      if (drag && drag.active)
        endDrag(
          {
            clientX: touchNowPt ? touchNowPt.x : 0,
            clientY: touchNowPt ? touchNowPt.y : 0
          },
          false
        );
    } catch (err) {}
    toggleMenu();
  }
  function onDocTouchStart(e) {
    try {
      if (touchDrag) return;
      if (!e.touches || e.touches.length !== 1) return;
      if (widgetUiHit(e.target)) return;
      var t = e.touches[0];
      if (
        !isWhaleHit({
          clientX: t.clientX,
          clientY: t.clientY
        })
      )
        return;
      touchDrag = {
        id: t.identifier
      };
      touchStartPt = {
        x: t.clientX,
        y: t.clientY
      };
      touchNowPt = {
        x: t.clientX,
        y: t.clientY
      };
      if ((menuBtnHide || dshwvTouchUI()) && !menuOpen && Date.now() - menuClosedAt > 600) {
        cancelTouchLongPress();
        touchLongPressTimer = setTimeout(fireTouchLongPressMenu, TOUCH_LONG_PRESS_MS);
      }
      try {
        e.preventDefault();
      } catch (err) {}
      touchListeners = lifetime.listenerScope();
      var touchOptions = {capture:true, signal:touchListeners.signal};
      document.addEventListener('touchmove', onDocTouchMove, {
        capture: true,
        passive: false,
        signal:touchListeners.signal
      });
      document.addEventListener('touchend', onDocTouchEnd, touchOptions);
      document.addEventListener('touchcancel', onDocTouchEnd, touchOptions);
      window.addEventListener('blur', onDocTouchEnd, touchOptions);
    } catch (err) {}
  }
  function onDocTouchMove(e) {
    if (e.touches && e.touches.length > 1) {
      onDocTouchEnd();
      return;
    }
    try {
      var t = e.touches && e.touches[0];
      if (t) {
        touchNowPt = {
          x: t.clientX,
          y: t.clientY
        };
        if (touchLongPressTimer && touchStartPt) {
          var dx = t.clientX - touchStartPt.x;
          var dy = t.clientY - touchStartPt.y;
          if (dx * dx + dy * dy > TOUCH_LONG_PRESS_SLOP * TOUCH_LONG_PRESS_SLOP) cancelTouchLongPress();
        }
      }
    } catch (err) {}
    try {
      e.preventDefault();
    } catch (err) {}
  }
  function onDocTouchEnd() {
    cancelTouchLongPress();
    if (touchDrag) touchEndedAt = Date.now();
    touchDrag = null;
    touchStartPt = null;
    touchNowPt = null;
    touchListeners?.close();
    touchListeners = null;
  }
  lifetime.listen(document, 'touchstart', onDocTouchStart, {
    capture: true,
    passive: false
  });
  var widgetCursor = '';
  function setWidgetCursor(v) {
    if (v === widgetCursor) return;
    widgetCursor = v;
    try {
      root.classList.toggle('dshwv-cursor-grab', v === 'grab');
      root.classList.toggle('dshwv-cursor-grabbing', v === 'grabbing');
    } catch (err) {}
  }
  function onWhaleWheel(e) {
    try {
      if (!e || !e.target) return;
      var hit = e.target;
      if (hit !== img && !(root && root.contains && root.contains(hit))) return;
      var prev = hit.style ? hit.style.pointerEvents : '';
      var under = null;
      try {
        if (hit.style) hit.style.pointerEvents = 'none';
        under = document.elementFromPoint(e.clientX, e.clientY);
      } catch (err) {}
      try {
        if (hit.style) hit.style.pointerEvents = prev;
      } catch (err) {}
      var sc = under;
      for (var hop = 0; sc && sc !== document.body && sc !== document.documentElement && hop < 12; hop++) {
        var st = null;
        try {
          st = window.getComputedStyle(sc);
        } catch (err) {}
        if (
          st &&
          (st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay') &&
          sc.scrollHeight > sc.clientHeight + 1
        )
          break;
        sc = sc.parentElement;
      }
      if (sc && sc !== document.body && sc !== document.documentElement) {
        var k = e.deltaMode === 1 ? 16 : 1;
        if (e.deltaY) sc.scrollTop += e.deltaY * k;
        if (e.deltaX) sc.scrollLeft += e.deltaX * k;
        e.preventDefault();
      }
    } catch (err) {}
  }
  try {
    root.addEventListener('wheel', onWhaleWheel, {
      passive: false
    });
  } catch (err) {}
  function onDocPointerMoveCursor(e) {
    if (drag && drag.active) {
      if (!e.buttons) {
        try {
          endDrag(e, true);
        } catch (err) {}
        return;
      }
      setWidgetCursor('grabbing');
      return;
    }
    var el = null;
    try {
      el = document.elementFromPoint(e.clientX, e.clientY);
    } catch (err) {}
    if (
      el &&
      el.closest &&
      (el.closest('.dshwv-pop') ||
        el.closest('.dshwv-menu') ||
        el.closest('.dshwv-menu-controls') ||
        el.closest('.dshwv-rolelist') ||
        el.closest('.dshwv-cropmask') ||
        el.closest('.dshwv-confirmmask') ||
        el.closest('.dshwv-audiolist') ||
        el.closest('.dshwv-audiomask') ||
        el.closest('.dshwv-snapmask') ||
        el.closest('.dshwv-bubmask') ||
        el.closest('.dshwv-framemask') ||
        el.closest('.dshwv-qedit') ||
        el.closest('.dshwv-usagepanel') ||
        el.closest('.dshwv-usage-mask') ||
        el.closest('.dshwv-resmask') ||
        el.closest('.dshwv-custmenu') ||
        el.closest('.dshwv-custbtn'))
    ) {
      setWidgetCursor('');
      if (!menuBtnHide) menuBtn.classList.add('dshwv-menu-btn-visible');
      return;
    }
    var over = isWhaleHit(e);
    setWidgetCursor(over ? 'grab' : '');
    if (!menuBtnHide) menuBtn.classList.toggle('dshwv-menu-btn-visible', over || menuOpen || dshwvTouchUI());
  }
  lifetime.listen(document, 'pointermove', onDocPointerMoveCursor, true);
  try {
    applyMenuBtnHideUI();
  } catch (err) {}
  function endDrag(e, clickAllowed, cancelled) {
    if (!drag || !drag.active) return;
    drag.active = false;
    pointerListeners?.close();
    pointerListeners = null;
    pressUp();
    root.classList.remove('dshwv-dragging');
    var noCoord =
      !e ||
      typeof e.clientX !== 'number' ||
      typeof e.clientY !== 'number' ||
      !isFinite(e.clientX) ||
      !isFinite(e.clientY);
    var zeroBoth = e && e.clientX === 0 && e.clientY === 0 && drag.moved;
    if (cancelled || noCoord || zeroBoth) {
      try {
        state.left = drag.origLeft;
        state.top = drag.origTop;
      } catch (err) {}
      setWidgetCursor('');
      settle();
      return;
    }
    setWidgetCursor(isWhaleHit(e) ? 'grab' : '');
    if (clickAllowed && !drag.moved) {
      if (longPressRecent()) return;
      whaleClick();
      return;
    }
    var dx = e.clientX - drag.startX;
    var dy = e.clientY - drag.startY;
    var left = clamp(drag.origLeft + dx, 0, Math.max(0, drag.vp.w - drag.w));
    var top = clampWidgetTop(drag.origTop + dy, Math.max(0, drag.vp.h - drag.h));
    var z = snapZones(left, top, drag.w, drag.h, drag.vp);
    if (z.zH === 'left') {
      state.h = 'left';
      state.hOff = 0;
    } else if (z.zH === 'right') {
      state.h = 'right';
      state.hOff = 0;
    } else {
      state.h = null;
      state.hOff = left;
    }
    if (z.zV === 'top') {
      state.v = 'top';
      state.vOff = 0;
    } else if (z.zV === 'bottom') {
      state.v = 'bottom';
      state.vOff = 0;
    } else {
      state.v = null;
      state.vOff = top;
    }
    state.flip = z.zH === 'left' ? true : z.zH === 'right' ? false : z.flip;
    state.left = left;
    state.top = top;
    settle();
    saveConfig();
  }
  function applyAnchorPos() {
    try {
      var a = JSON.parse(localStorage.getItem('timeline.whale.pos') || 'null');
      if (
        !a ||
        a.v !== 2 ||
        (a.hAnchor !== 'left' && a.hAnchor !== 'right') ||
        typeof a.hDist !== 'number' ||
        (a.vAnchor !== 'top' && a.vAnchor !== 'bottom') ||
        typeof a.vDist !== 'number'
      )
        return false;
      var vp = viewport();
      var w = root.offsetWidth || root.getBoundingClientRect().width || 0;
      var h = root.offsetHeight || root.getBoundingClientRect().height || 0;
      var maxOffH = Math.max(0, vp.w - w);
      var maxOffV = Math.max(0, vp.h - h);
      var hDist = isFinite(a.hDist) ? clamp(a.hDist, 0, maxOffH) : 0;
      var vDist = isFinite(a.vDist) ? clamp(a.vDist, 0, maxOffV) : 0;
      var healed = hDist !== a.hDist || vDist !== a.vDist;
      var effectiveRightDist = a.hAnchor === 'right' ? hDist + (scrollGapOn ? rightGap() : 0) : hDist;
      var l = a.hAnchor === 'left' ? hDist : vp.w - effectiveRightDist - w;
      var t = a.vAnchor === 'top' ? vDist : vp.h - vDist - h;
      state.left = clamp(l, 0, maxOffH);
      state.top = clampWidgetTop(clamp(t, 0, maxOffV), maxOffV);
      state.h = a.hAnchor;
      state.hOff = hDist;
      state.v = a.vAnchor;
      state.vOff = vDist;
      refreshFlip();
      if (healed)
        try {
          saveAnchorPos();
        } catch (err) { void reportDiagnostic('ui.preference_unavailable', err); }
      return true;
    } catch (err) {
      void reportDiagnostic('ui.preference_unavailable', err);
      return false;
    }
  }
  lifetime.listen(window, 'resize', function () {
    if (state.h === null && state.v === null && applyAnchorPos()) return;
    settle();
  });
  var rect0 = root.getBoundingClientRect();
  state.left = rect0.left;
  state.top = rect0.top;
  express();
  render();
  applySoundSet();
  setupHitTest(initRoleUrl);
  loadRoles();
  loadAudio();
  loadBubbleCfg();
  function sizeCfgApply(d) {
    legacyHost = d?.versionLabel === 'Timeline';
    if (d && typeof d.scale === 'number' && d.scale >= MIN_SCALE - 0.1 && d.scale <= MAX_SCALE + 0.1) {
      state.scale = d.scale;
      root.style.setProperty('--dshw-scale', String(d.scale));
      scaleInput.value = String(d.scale);
      scaleNumber.value = String(scaleToDisplay(d.scale));
      settle();
    }
    if (d && typeof d.pressOn === 'boolean') pressOn = d.pressOn !== false;
    if (d && typeof d.vol === 'number') {
      soundVol = d.vol;
      if (typeof d.sound !== 'boolean') soundOn = soundVol > 0;
      volInput.value = String(soundVol);
      volPct.textContent = Math.round(soundVol * 100) + '%';
      try {
        if (pressAudio) pressAudio.volume = soundVol;
        if (releaseAudio) releaseAudio.volume = soundVol;
      } catch (err) {}
    }
    if (d && typeof d.sound === 'boolean') {
      soundOn = d.sound;
      try {
        soundToggle.checked = soundOn;
      } catch (err) {}
    }
    if (d && typeof d.soundSet === 'string' && d.soundSet) {
      soundSet = d.soundSet;
      setAudioBtnText(audioGroupName(soundSet));
      applySoundSet();
    }
    if (d && typeof d.bubbleOn === 'boolean') {
      bubbleOn = d.bubbleOn;
      bubbleToggle.checked = bubbleOn;
    }
    if (d && typeof d.scrollGapOn === 'boolean') {
      scrollGapOn = d.scrollGapOn;
      scrollGapToggle.checked = scrollGapOn;
      scrollGapInput.disabled = !scrollGapOn;
    }
    if (d && typeof d.scrollGapPx === 'number') {
      scrollGapPx = d.scrollGapPx > 0 ? Math.round(d.scrollGapPx) : 0;
      scrollGapInput.value = String(scrollGapPx);
    }
    if (d && typeof d.menuBtnHide === 'boolean') {
      menuBtnHide = d.menuBtnHide;
      if (menuHideToggle) menuHideToggle.checked = menuBtnHide;
    }
    applyMenuBtnHideUI();
    try {
      if (applyAnchorPos()) {
        settle();
        setTimeout(function () {
          try {
            settle();
          } catch (err) {}
        }, 500);
      }
    } catch (err) {}
    configLoaded = true;
    if (configSavePending) {
      configSavePending = false;
      try {
        saveConfig();
      } catch (err) {}
    }
  }
  function loadSizeCfg() {
    if (sizeWrite) return sizeWrite;
    const version = sizeSaveVersion;
    return requestJson(SIZE_URL, {cache:'no-store'}, '桌宠设置读取失败')
      .then(function (d) {
        if (!Number.isFinite(d?.scale)) throw new Error('桌宠设置响应无效');
        if (version === sizeSaveVersion) sizeCfgApply(d);
      })
      .catch(function (error) {
        if (version !== sizeSaveVersion) return;
        configLoaded = false;
        void reportDiagnostic('ui.request_failed', error);
        dshwvToast('桌宠设置读取失败，已暂停保存', 'no');
      });
  }
  loadSizeCfg();
  var sizeCfgAt = 0;
  function resyncSizeCfg() {
    try {
      var last = Number(sizeCfgAt) || 0;
      var now = Date.now();
      if (now - last < 2e3) return;
      sizeCfgAt = now;
      loadSizeCfg();
    } catch (err) {}
  }
  try {
    lifetime.listen(document, 'visibilitychange', function () {
      try {
        if (!document.hidden) resyncSizeCfg();
      } catch (err) {}
    });
  } catch (err) {}
  const modalControls =
    'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]';
  function visibleControls(layer) {
    return Array.from(layer.querySelectorAll(modalControls)).filter(
      (el) => el.getClientRects().length && !el.closest('[inert]')
    );
  }
  for (const [layer, label] of [
    [bubbleMask, '自定义泡泡'],
    [bubbleItemMask, '编辑泡泡内容'],
    [moduleMask, '编辑模块'],
    [frameEditMask, '泡泡框设计器'],
    [confirmMask, '确认']
  ]) {
    if (!layer) continue;
    layer.setAttribute('role', 'dialog');
    layer.setAttribute('aria-modal', 'true');
    layer.setAttribute('aria-label', label);
    layer.tabIndex = -1;
    let isOpen = false,
      opener = null;
    lifetime.observe(MutationObserver, () => {
      const open = layer.style.display !== 'none';
      if (open === isOpen) return;
      isOpen = open;
      if (open) {
        opener = document.activeElement;
        layer.focus({
          preventScroll: true
        });
      } else if (
        opener?.isConnected &&
        opener.getClientRects().length &&
        (!document.activeElement || document.activeElement === document.body || layer.contains(document.activeElement))
      )
        opener.focus({
          preventScroll: true
        });
    }).observe(layer, {
      attributes: true,
      attributeFilter: ['style']
    });
    layer.addEventListener('keydown', (e) => {
      if (e.defaultPrevented) return;
      if (e.key === 'Escape') {
        const cancel = visibleControls(layer).find(
          (b) => b.tagName === 'BUTTON' && (b.textContent === '取消' || b.textContent === '关闭')
        );
        if (cancel) {
          e.preventDefault();
          e.stopPropagation();
          cancel.click();
        }
      } else if (e.key === 'Tab') {
        const controls = visibleControls(layer);
        const edge = e.shiftKey ? controls[0] : controls.at(-1);
        if (controls.length && (document.activeElement === edge || document.activeElement === layer)) {
          e.preventDefault();
          (e.shiftKey ? controls.at(-1) : controls[0]).focus();
        }
      }
    });
  }
  bubblePalEl.addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.matches('.dshwv-palchip,.dshwv-paladd')) {
      e.preventDefault();
      if (!e.repeat) e.target.click();
    }
  });
  return {
    updateClock(value) {
      timelineClock = value;
      drawTimelineClock();
      floatingClock.update(value);
    },
    clockVisible() {
      return floatingClock.visible() || !!(bubbleShown && bubbleScene?.kind === 'clock');
    },
    close() {
      hideBubble();
      closeMenu();
    },
    destroy() { lifetime.dispose(); }
  };
}
