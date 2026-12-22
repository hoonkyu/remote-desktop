const encoderLabel = name =>
  ({nvcudah264enc: 'GPU NVENC', vaapih264enc: 'GPU VA-API', videotoolbox: 'GPU VideoToolbox'})[name] || 'CPU';
class DesktopVideo {
  constructor(canvas, ctx, status) {
    this.paints = 0;
    this.canvas = canvas;
    this.ctx = ctx;
    this.status = status;
    this.close();
  }

  close(fallback = false) {
    clearInterval(this.monitor);
    this.reader?.cancel().catch(() => {});
    this.reader = null;
    this.pc?.close();
    this.pc = null;
    if (this.video) {
      this.video.srcObject = null;
      this.video.remove();
      this.video = null;
    }
    this.offer = null;
    this.refinement = this.snapshot = this.stillBase = null;
    this.visibleBase = this.recheckAt = this.jpegPaint = null;
    this.probeUntil = this.lastRequest = 0;
    this.probeSupported = false;
    this.streaming = false;
    this.idle = false;
    this.metrics = {};
    this.resetControl();
    this.fallback = fallback;
    this.status.textContent = 'JPEG';
  }

  async start(meta) {
    this.close();
    this.meta = meta;
    if (!window.RTCPeerConnection || !window.RTCRtpReceiver || meta.tiles.length !== 1 ||
        meta.size.reduce((area,n) => area*(n+n%2),1) > 4096*2160) return;
    let pc;
    try {
      const all = RTCRtpReceiver.getCapabilities('video').codecs;
      const codecs = all.filter(c =>
        c.mimeType.toLowerCase() === 'video/h264' && c.sdpFmtpLine?.includes('packetization-mode=1') &&
        c.sdpFmtpLine.includes('profile-level-id=42'));
      if (!codecs.length) return;
      codecs.push(...all.filter(c => c.mimeType.toLowerCase() === 'video/rtx'));
      pc = this.pc = new RTCPeerConnection({iceServers: []});
      const t = pc.addTransceiver('video', {direction: 'recvonly'});
      t.setCodecPreferences(codecs);
      const video = this.video = document.createElement('video');
      video.muted = video.playsInline = true;
      video.className = 'media-source';
      document.body.append(video);
      let last = performance.now(), prev;
      const fail = reason => {
        if (this.pc !== pc) return;
        this.fallbackReason = reason;
        this.pendingStats = this.receiveStats();
        this.close(true);
      };
      pc.ontrack = e => {
        if (this.pc !== pc) return;
        try {
          if ('jitterBufferTarget' in e.receiver) e.receiver.jitterBufferTarget = 0;
          else if ('playoutDelayHint' in e.receiver) e.receiver.playoutDelayHint = 0;
        } catch { }
        const draw = frame => {
          last = this.lastDraw = performance.now();
          const {width, height} = this.canvas;
          this.ctx.drawImage(frame, 0, 0, width, height, 0, 0, width, height);
          this.refinement = this.visibleBase = null;
          this.probeUntil = 0;
          this.paints++;
          this.streaming = true;
        };
        const playback = () => {
          if (this.pc !== pc) return;
          if (!video.requestVideoFrameCallback) return fail('error');
          this.metrics.renderer = 'video';
          video.srcObject = new MediaStream([e.track]);
          video.play().catch(() => fail('error'));
          const paint = () => {
            if (this.pc !== pc) return;
            if (video.readyState >= 2) draw(video);
            video.requestVideoFrameCallback(paint);
          };
          video.requestVideoFrameCallback(paint);
        };
        if (!window.MediaStreamTrackProcessor) return playback();
        const consume = async () => {
          const processor = new MediaStreamTrackProcessor({track:e.track, maxBufferSize:1});
          const reader = this.reader = processor.readable.getReader();
          try {
            while (this.pc === pc) {
              const {value,done} = await reader.read();
              if (done) break;
              try {
                if (this.pc === pc) {
                  draw(value);
                  this.metrics.renderer = 'direct';
                }
              } finally { value.close(); }
            }
          } finally {
            if (this.reader === reader) this.reader = null;
            await reader.cancel().catch(() => {});
          }
        };
        consume().then(playback, playback);
      };
      this.monitor = setInterval(async () => {
        if (this.pc !== pc) return;
        if (this.streaming && this.idle && pc.connectionState === 'connected') last = performance.now();
        if (this.streaming && !this.idle && performance.now() - last > 2200 && this.onFreeze)
          return this.onFreeze();
        if (['failed','closed'].includes(pc.connectionState)) return fail('failed');
        if (performance.now() - last > 5000) return fail('nodata');
        try {
          const report = await pc.getStats();
          if (this.pc !== pc) return;
          report.forEach(s => {
            if (s.type === 'candidate-pair' && s.nominated && s.currentRoundTripTime != null)
              this.metrics.rttMs = Math.round(s.currentRoundTripTime * 1000);
            if (s.type !== 'inbound-rtp' || s.kind !== 'video') return;
            this.inbound = {received: s.framesReceived, decoded: s.framesDecoded,
              dropped: s.framesDropped, keyframes: s.keyFramesDecoded, pli: s.pliCount,
              nack: s.nackCount, lost: s.packetsLost, freezes: s.freezeCount};
            if (prev) {
              const lost = Math.max(0, s.packetsLost - prev.packetsLost);
              const count = lost + s.packetsReceived - prev.packetsReceived;
              this.metrics.lossPercent = count ? Math.round(1000 * lost/count)/10 : 0;
              this.metrics.dropped = s.framesDropped;
              this.metrics.kbps = Math.round((s.bytesReceived-prev.bytesReceived)*8/Math.max(1,s.timestamp-prev.timestamp));
              const emitted = s.jitterBufferEmittedCount - prev.jitterBufferEmittedCount;
              this.metrics.bufferMs = emitted > 0 ?
                Math.round(1000*(s.jitterBufferDelay-prev.jitterBufferDelay)/emitted) : null;
              const decoded = s.framesDecoded - prev.framesDecoded;
              this.metrics.decodeMs = decoded ? Math.round(1000*(s.totalDecodeTime-prev.totalDecodeTime)/decoded) : null;
              this.metrics.jitterMs = Math.round((s.jitter || 0)*1000);
              if (count > 0 && viewer.adaptVideo) {
                this.observe('network', lost/count > 0.025 || s.jitter > 0.08,
                  lost/count > 0.025 ? 'packet loss' : 'jitter');
                this.observe('decode', s.framesDropped - prev.framesDropped > 3 ||
                  this.metrics.decodeMs > 1000/(this.metrics.limit || 30), 'display lag');
              }
            }
            prev = s;
          });
        } catch { }
      }, 1000);
      const offer = await pc.createOffer();
      if (this.pc !== pc) return;
      await pc.setLocalDescription(offer);
      if (this.pc === pc) this.offer = offer.sdp;
    } catch {
      if (this.pc === pc) {
        this.fallbackReason = 'error';
        this.close(true);
      }
    }
  }

  receiveStats() {
    const out = {};
    for (const [key, value] of Object.entries(this.inbound || {}))
      if (Number.isFinite(value)) out[key] = Math.max(0, Math.round(value));
    if (this.lastDraw) out.sinceFrameMs = Math.round(performance.now() - this.lastDraw);
    return out;
  }

  resetControl() {
    this.control = {network: {level:0, streak:0}, decode: {level:0, streak:0}};
    delete this.metrics.reason;
    delete this.metrics.adjustedAt;
  }

  observe(key, bad, reason) {
    const state = this.control[key];
    state.streak = bad ? Math.max(0,state.streak)+1 : Math.min(0,state.streak)-1;
    if (Math.abs(state.streak) < 2) return;
    state.streak = 0;
    const level = Math.max(0, Math.min(4, state.level + (bad ? 1 : -1)));
    if (level === state.level) return;
    state.level = level;
    this.metrics.reason = bad ? reason : (key === 'network' ? 'network recovered' : 'display recovered');
    this.metrics.adjustedAt = new Date().toLocaleTimeString('en-US',{hour12:false});
  }

  request(msg) {
    if (msg.resolution || msg.display || msg.switch) this.close();
    if (this.offer) {
      msg.offer = this.offer;
      this.offer = null;
      msg.videoRestart = this.restartReason || 'start';
      this.restartReason = null;
    }
    if (this.fallback) {
      msg.fallback = true;
      this.fallback = false;
      if (this.fallbackReason) msg.fallbackReason = this.fallbackReason;
      this.fallbackReason = null;
    }
    if (this.pendingStats && (msg.fallback || msg.offer)) {
      msg.videoStats = this.pendingStats;
      this.pendingStats = null;
    }
    this.recheckAt = this.visibleBase == null && this.stillBase != null ? this.paints : null;
    this.lastRequest = performance.now();
    if (this.pc) msg.videoSettings = {
      profile: viewer.videoProfile, fps: Number(viewer.fpsLimit),
      mbps: viewer.bitrateMode === 'manual' ? viewer.bitrate : 0,
      adapt: viewer.adaptVideo, floor: viewer.keepFloor, refine: viewer.refineStill,
      stillBase: this.stillBase, patchV1: this.canPatch(),
      network: this.control.network.level, decode: this.control.decode.level,
    };
  }

  shouldProbe(now) {
    return this.probeSupported && this.canPatch() &&
      now < this.probeUntil && now - this.lastRequest < 70;
  }

  visibleFormat() {
    if (!this.streaming || this.jpegPaint === this.paints) return 'jpeg';
    return this.visibleBase != null ? 'png' : 'h264';
  }

  canPatch() {
    return !!(this.streaming && viewer.refineStill && this.snapshot &&
      this.visibleBase != null && this.visibleBase === this.stillBase &&
      !this.control.network.level && !this.control.decode.level);
  }

  paintDirect(img, meta) {
    const {stillRect:rect, stillParent:parent, stillBase:base, rtc} = meta;
    if (!this.canPatch() || meta.still !== 'png' || parent !== this.visibleBase ||
        !Number.isSafeInteger(base) || base <= parent || rtc?.confirmedBase !== base ||
        rtc.stillStatus !== 'sent' || !Array.isArray(rect) || rect.length !== 4 ||
        !rect.every(Number.isSafeInteger) || rect[0] < 0 || rect[1] < 0 ||
        rect[2] > this.canvas.width || rect[3] > this.canvas.height ||
        img.width !== rect[2]-rect[0] || img.height !== rect[3]-rect[1]) return;
    this.snapshot.getContext('2d').drawImage(img, rect[0], rect[1]);
    this.ctx.drawImage(img, rect[0], rect[1]);
    this.visibleBase = this.stillBase = base;
    this.probeUntil = 0;
    this.metrics.stillFormat = 'png';
    for (const key of ['refinements', 'patches', 'directPatches'])
      this.metrics[key] = (this.metrics[key] || 0)+1;
    this.paints++;
  }

  update(info) {
    if (!info || !this.pc) return;
    if (info.fallback) {
      const meta = this.meta;
      this.close();
      if (info.retry && meta && !this.retried) {
        this.retried = true;
        setTimeout(() => {
          if (!this.pc && !this.fallback && !document.hidden && ws?.readyState === 1) {
            this.restartReason = 'retry';
            this.start(meta);
          }
        }, 300);
      }
      return;
    }
    this.probeSupported = info.tileProbe === true;
    this.metrics.encoder = encoderLabel(info.encoder);
    Object.assign(this.metrics, {
      captureFormat: info.captureFormat, frameWake: info.frameWake,
      captureAgeMs: info.captureAgeMs, captureAgeP95Ms: info.captureAgeP95Ms,
      conversionMs: info.conversionMs, conversionP95Ms: info.conversionP95Ms,
      encodeP95Ms: info.encodeP95Ms, encodeMs: info.encodeMs, baseKbps: info.baseKbps, targetKbps: info.kbps,
      skipDuplicates: info.skipDuplicates,
      limit: info.fps, stillStatus: info.stillStatus, network: info.network, decode: info.decode,
    });
    this.idle = !!info.idle;
    if (this.recheckAt === this.paints && !this.refinement && viewer.refineStill &&
        this.streaming && this.snapshot && this.stillBase != null &&
        info.stillStatus === 'sent' && info.confirmedBase === this.stillBase) {
      this.ctx.drawImage(this.snapshot, 0, 0);
      this.visibleBase = this.stillBase;
      this.paints++;
    }
    this.recheckAt = null;
    if (this.refinement) {
      if (info.stillStatus === 'sent' && viewer.refineStill) {
        const {img,base,parent,rect} = this.refinement;
        if (info.confirmedBase !== undefined && info.confirmedBase !== base) {
          this.refinement = null;
          return;
        }
        if (rect && parent !== undefined && parent !== this.stillBase)
          return this.close(true);
        if (base != null && (!rect || this.snapshot)) {
          if (!this.snapshot || this.snapshot.width !== this.canvas.width || this.snapshot.height !== this.canvas.height) {
            this.snapshot = document.createElement('canvas');
            this.snapshot.width = this.canvas.width;
            this.snapshot.height = this.canvas.height;
          }
          this.snapshot.getContext('2d').drawImage(img,rect?.[0] || 0,rect?.[1] || 0);
          this.stillBase = base;
          if (rect) this.metrics.patches = (this.metrics.patches || 0)+1;
        } else {
          this.snapshot = this.stillBase = null;
        }
        if (rect && !this.snapshot) return this.close(true);
        this.ctx.drawImage(this.snapshot || img,0,0);
        this.visibleBase = this.stillBase;
        if (this.refinement.format === 'jpeg') this.jpegPaint = this.paints + 1;
        this.metrics.stillFormat = this.refinement.format;
        this.metrics.refinements = (this.metrics.refinements || 0) + 1;
        this.paints++;
      }
      this.refinement = null;
    }
    const pc = this.pc;
    if (info.answer) pc.setRemoteDescription({type:'answer',sdp:info.answer}).catch(() => {
      if (pc === this.pc) this.close(true);
    });
    if (!this.streaming) return;
    const label =
      'WebRTC · H.264 · ' + encoderLabel(info.encoder) +
      ' · target ' + (info.kbps/1000).toFixed(1) + ' Mbps · max ' + info.fps + ' fps';
    if (this.status.textContent !== label) this.status.textContent = label;
  }
}
