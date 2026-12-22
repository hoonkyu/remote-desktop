'use strict';
const $ = (id) => document.getElementById(id);
const gpuCanvas = !!navigator.userAgentData;
const canvas = document.querySelector('canvas'),
  ctx = canvas.getContext('2d', { alpha: false, willReadFrequently: !gpuCanvas });
const videoStream = new DesktopVideo(canvas, ctx, $('transport'));
const codes = {};
const row = (start, keys) => keys.split(' ').forEach((code, i) => (codes[code] = start + i + 8));
row(
  1,
  'Escape Digit1 Digit2 Digit3 Digit4 Digit5 Digit6 Digit7 Digit8 Digit9 Digit0 Minus Equal Backspace Tab KeyQ KeyW KeyE KeyR KeyT KeyY KeyU KeyI KeyO KeyP BracketLeft BracketRight Enter ControlLeft KeyA KeyS KeyD KeyF KeyG KeyH KeyJ KeyK KeyL Semicolon Quote Backquote ShiftLeft Backslash KeyZ KeyX KeyC KeyV KeyB KeyN KeyM Comma Period Slash ShiftRight NumpadMultiply AltLeft Space CapsLock F1 F2 F3 F4 F5 F6 F7 F8 F9 F10 NumLock ScrollLock Numpad7 Numpad8 Numpad9 NumpadSubtract Numpad4 Numpad5 Numpad6 NumpadAdd Numpad1 Numpad2 Numpad3 Numpad0 NumpadDecimal',
);
row(86, 'IntlBackslash F11 F12');
row(96, 'NumpadEnter ControlRight NumpadDivide');
row(100, 'AltRight');
codes.PrintScreen = 107;
Object.assign(codes, {IntlRo: 97, Convert: 100, NonConvert: 102, KanaMode: 101,
  Lang1: 130, Lang2: 131, IntlYen: 132, ContextMenu: 135, Pause: 127});
row(102, 'Home ArrowUp PageUp ArrowLeft ArrowRight End ArrowDown PageDown Insert Delete');
row(125, 'MetaLeft MetaRight');
let ws = null,
  gen = 0,
  events = [],
  mode = '',
  switching = false,
  stopping = false;
const MESSAGES = {
  unavailable: 'Check the GNOME session and screen sharing settings on the remote PC.',
  interrupted: 'The protected session was not ready or has ended.',
  'protection-disabled': 'Protected mode is turned off on this PC.',
  'protected-only': 'The administrator allows only protected mode.',
  'lock-unconfirmed': 'Could not confirm the lock from the last connection. Check the lock state on site.',
  busy: 'Another connection is in use.',
  'time-limit': 'The connection time set by the administrator has run out.',
  'policy-denied': 'The server transfer policy does not allow this.',
  'transfer-failed': 'Transfer failed. Check the selection, file type, and size.',
  locked: 'Available after unlocking.',
  'screen-changed': 'The screen changed. Try again.',
  'too-many-items': 'The folder has more than 1,024 items or is nested too deeply. Compress it before copying.',
  'hidden-in-folder': 'Folders that contain hidden files cannot be sent. Compress it before copying.',
  'link-in-folder': 'Folders or apps that contain links cannot be sent. Compress it before copying.',
  'name-too-long': 'The file name is too long. Shorten it and try again.',
  'bad-name': 'The file is hidden or its name has characters that cannot be used.',
  'too-many-files': 'You can copy up to 32 files at a time.',
  'link-not-allowed': 'Links cannot be sent. Copy the original file.',
  'copy-busy': 'The previous copy has not finished. Check whether a permission prompt is open on the Mac.',
  'session-ended': 'The connection has ended.',
  'paste-permission': 'Allow pasting for RD Web in System Settings > Privacy & Security on the Mac.',
  'unsupported-request': 'This request is not supported.',
  'type-failed': 'Could not type the text.',
  'resize-unavailable': 'The remote resolution cannot be changed in the current configuration.',
  'resize-unsupported': 'This resolution is not supported.',
  'resize-refused': 'GNOME refused the resolution change.',
  'single-display': 'The Mac server shows one monitor at a time.',
};
const messageFor = (code) => MESSAGES[code] ?? code;
function note(text) {
  $('notice').textContent = text;
  $('notice').scrollTop = 0;
  if (document.body.classList.contains('maximized')) toast(text);
}
const main = document.querySelector('main');
const canProtect = document.body.dataset.protection !== 'off';
const macHost = document.body.dataset.host === 'mac';
const hostName = macHost ? 'Mac' : 'Ubuntu';
const policy = JSON.parse(document.body.dataset.policy || '{}');
const permitted = (direction, kind) => policy[direction]?.includes(kind) ?? true;
const modeKey = 'rd-web.connectionMode';
let preferredMode = canProtect ? 'protected' : 'normal';
try {
  if (canProtect && !policy.protectedOnly && localStorage.getItem(modeKey) === 'normal') preferredMode = 'normal';
} catch { }
function showPreference() {
  const secure = preferredMode === 'protected';
  $('nextMode').value = preferredMode;
  $('loginHint').textContent = secure ? 'Connecting curtains the on-site screen and blocks on-site input.' :
    (canProtect ? 'The on-site user can also see and use the screen.' :
      'This PC supports normal mode only. The on-site user can also see and use the screen.');
}
showPreference();
$('nextMode').disabled = !canProtect || !!policy.protectedOnly;
$('mic').disabled = policy.microphone === false;
if (document.body.dataset.policy) {
  const names = {'text/plain':'text', 'image/png':'images', files:'files'};
  const list = items => items.map(k => names[k]).join(', ') || 'none';
  $('policyHint').textContent = 'Server policy · send ' + list(policy.upload) + ' / receive ' + list(policy.download);
  $('policyHint').hidden = false;
}
function saveMode(kind) {
  if (!canProtect || preferredMode === kind) return;
  preferredMode = kind;
  try {
    localStorage.setItem(modeKey, preferredMode);
  } catch {
    note('Browser storage is blocked, so settings apply to this tab only.');
  }
  showPreference();
}
let metaNow,
  pending = {},
  timer,
  lastAttempt = '',
  panels = [];
if (!('showPopover' in $('guide'))) {
  $('help').onclick = () => $('guide').showModal();
  $('closeGuide').onclick = () => $('guide').close();
}

function extra(open) {
  $('extra').classList.toggle('open', open);
  $('more').setAttribute('aria-expanded', String(open));
}
$('more').onclick = () => {
  settings(false);
  transfer(false);
  extra(!$('extra').classList.contains('open'));
};
document.addEventListener('click', (e) => {
  if ($('extra').classList.contains('open') && !$('more').contains(e.target)) extra(false);
});
document.addEventListener(
  'keydown',
  (e) => {
    if (e.key !== 'Escape' || e.isComposing) return;
    if (!$('settings').hidden) {
      e.preventDefault();
      e.stopPropagation();
      closeSettings();
      return;
    }
    if (document.body.classList.contains('tools-open') && $('transfer').hidden &&
        !$('extra').classList.contains('open')) {
      e.preventDefault();
      e.stopPropagation();
      showTools(false);
      focusRemote();
      return;
    }
    if (canvas.hidden) return;
    if ($('settings').hidden && $('transfer').hidden && !$('extra').classList.contains('open'))
      return;
    e.preventDefault();
    settings(false);
    transfer(false);
    extra(false);
    focusRemote();
  },
  true,
);
const viewerKey = 'rd-web.viewer.v1';
const defaults = {
  videoProfile: 'sharp', fpsLimit: '30', bitrateMode: 'auto', bitrate: 18,
  adaptVideo: true, keepFloor: true, refineStill: true, showStats: false, startMax: true, corner: 'top-right', scale: 'fit', density: 'device', display: '', resolution: 'original', quality: 75,
  share: true, shareText: true, rich: false, shareImages: true, shareFiles: true, remoteCtrl: false, autoImage: true,
  listen: false, music: false, volume: 80, voiceFilter: true,
};
const clipOptions = ['share', 'shareText', 'rich', 'shareImages', 'shareFiles', 'remoteCtrl', 'autoImage'];
function readViewer() {
  const result = { ...defaults };
  try {
    const stored = JSON.parse(localStorage.getItem(viewerKey));
    if (!stored) return result;
    if (stored.fast === true) result.fpsLimit = '60';
    for (const [key, value] of Object.entries(result)) {
      const item = stored[key];
      if (typeof item !== typeof value) continue;
      if (typeof item === 'number' && (!Number.isInteger(item) ||
          item < Number($(key).min) || item > Number($(key).max))) continue;
      if (['corner','scale','density','videoProfile','fpsLimit','bitrateMode'].includes(key) && !hasOption(key, item)) continue;
      if (key === 'resolution' && !/^(original|auto|\d{1,5}x\d{1,5})$/.test(item)) continue;
      if (key === 'display' && item.length > 256) continue;
      result[key] = item;
    }
  } catch { }
  return result;
}
function hasOption(id, value) {
  return [...$(id).options].some(option => option.value === value);
}
let viewer = readViewer();
function persistViewer() {
  try { localStorage.setItem(viewerKey, JSON.stringify(viewer)); }
  catch { note('Browser storage is blocked, so settings apply to this tab only.'); }
}
let selectedInput = '', selectedOutput = '';
async function audioDevices() {
  const devices = await navigator.mediaDevices?.enumerateDevices?.().catch(() => []) || [];
  for (const [name, kind] of [['inputDevice','audioinput'],['outputDevice','audiooutput']]) {
    const field = $(name), current = field.value;
    const options = devices.filter(d => d.kind === kind && d.deviceId && d.deviceId !== 'default');
    field.replaceChildren(new Option('System default',''), ...options.map((d,i) => new Option(d.label || 'Device ' + (i+1), d.deviceId)));
    field.value = hasOption(name,current) ? current : '';
    field.disabled = !options.length || (kind === 'audiooutput' ? !window.AudioContext?.prototype.setSinkId : policy.microphone === false);
  }
}
navigator.mediaDevices?.addEventListener?.('devicechange', async () => {
  await audioDevices();
  if (selectedOutput && !hasOption('outputDevice',selectedOutput)) {
    selectedOutput = '';
    mute();
    note('The output device was disconnected. Turn sound back on.');
  }
  if (selectedInput && !hasOption('inputDevice',selectedInput)) {
    selectedInput = '';
    stopMic();
    note('The input device was disconnected, so the microphone was stopped.');
  }
});
function category(page) {
  if (page === 'audio') audioDevices();
  for (const button of $('categories').children) {
    const active = button.dataset.page === page;
    button.setAttribute('aria-pressed', String(active));
    $(button.dataset.page).hidden = !active;
  }
}
for (const button of $('categories').children) button.onclick = () => category(button.dataset.page);
function dependencies() {
  const off = !$('share').checked;
  for (const key of ['shareText','shareImages','shareFiles','remoteCtrl']) $(key).disabled = off;
  for (const [id,kind] of Object.entries({shareText:'text/plain',shareImages:'image/png',shareFiles:'files'}))
    $(id).disabled = off || !(permitted('upload',kind) || permitted('download',kind));
  $('rich').disabled = off || !$('shareText').checked || $('shareText').disabled;
  $('autoImage').disabled = !permitted('download','image/png') || off || !$('shareImages').checked || $('remoteCtrl').checked;
  $('shareHint').textContent = off
    ? 'Cross-device copy and file transfer are turned off. ' + (macHost ? '⌘C/X/V' : 'Ctrl+C/X/V') + ' still works inside ' + hostName + '.'
    : 'Choose what to allow. Settings are saved in this browser.';
  const manual = $('bitrateMode').value === 'manual';
  $('rateRow').hidden = !manual;
  $('keepFloor').disabled = !$('adaptVideo').checked;
  $('rateHint').textContent = manual ? '1–100 Mbps · the quality slider applies to JPEG only.' :
    'At quality 75 and 30 fps: FHD 10 Mbps · QHD 18 Mbps · 4K 35 Mbps (sharpness first)';
  $('level').value = $('quality').value;
  $('volumeValue').value = $('volume').value + '%';
  $('volume').disabled = !$('listen').checked;
  $('densityRow').hidden = $('resolution').value !== 'auto';
  pixelAdvice();
}
function editViewer(values) {
  for (const [key,value] of Object.entries(values)) {
    if (typeof value === 'boolean') $(key).checked = value;
    else $(key).value = value;
  }
  $('inputDevice').value = values === defaults ? '' : selectedInput;
  $('outputDevice').value = values === defaults ? '' : selectedOutput;
  $('nextMode').value = values === defaults && canProtect ? 'protected' : preferredMode;
  if (!$('display').value && metaNow) $('display').value = metaNow.primary;
  $('quiet').disabled = !metaNow;
  $('quiet').checked = values !== defaults && quietOutput;
  $('useMic').disabled = !metaNow || policy.microphone === false;
  $('useMic').checked = values !== defaults && !!recorder;
  dependencies();
}
$('settings').oninput = dependencies;
$('resolution').onchange = () => {
  if ($('resolution').value === 'auto') $('scale').value = 'fit';
  defaultHint();
  dependencies();
};
$('defaults').onclick = () => editViewer(defaults);
function settings(open, page = 'general') {
  $('settings').hidden = !open;
  for (const name of ['view','beforeSettings']) $(name).setAttribute('aria-expanded', String(open));
  if (!open) return;
  transfer(false);
  extra(false);
  $('monitorRow').hidden = !metaNow;
  displayButtons();
  if (!metaNow) {
    $('resolution').replaceChildren(new Option('Keep current resolution','original'), new Option('Auto-fit to window','auto'));
    if (!hasOption('resolution',viewer.resolution)) $('resolution').add(new Option(viewer.resolution,viewer.resolution));
    $('resolution').disabled = false;
    $('hint').textContent = 'Monitors and supported resolutions are available after connecting. Changing the resolution also changes the on-site screen.';
    $('size').textContent = $('transport').textContent = '';
  }
  editViewer(viewer);
  describeResolution();
  category(page);
  $('dismiss').focus({ preventScroll: true });
}
document.addEventListener('pointerdown', e => {
  if (!$('settings').hidden && !$('settings').contains(e.target) &&
      !$('view').contains(e.target) && !$('beforeSettings').contains(e.target)) settings(false);
});
function closeSettings() {
  settings(false);
  if (metaNow) {
    focusRemote();
    deferFold();
  } else $('beforeSettings').focus();
}
$('view').onclick = $('beforeSettings').onclick = () => {
  if ($('settings').hidden) settings(true);
  else closeSettings();
};
$('dismiss').onclick = $('cancelSettings').onclick = closeSettings;
$('sharingSettings').onclick = () => settings(true, 'sharing');
$('applySettings').onclick = () => {
  if (!$('bitrate').checkValidity()) {
    if ($('bitrateMode').value === 'manual') {
      category('screen');
      $('bitrate').reportValidity();
      return;
    }
    $('bitrate').value = viewer.bitrate;
  }
  const previous = viewer;
  const next = { ...previous };
  for (const [key, value] of Object.entries(defaults)) {
    if (key === 'display' && !metaNow) continue;
    if (typeof value === 'boolean') next[key] = $(key).checked;
    else next[key] = typeof value === 'number' ? Number($(key).value) : $(key).value;
  }
  if (next.share && !next.shareText && !next.shareImages && !next.shareFiles) {
    category('sharing');
    $('shareHint').textContent = 'Select at least one item or turn off the cross-device clipboard.';
    return;
  }
  const monitor = next.display;
  if (metaNow && metaNow.displays.length > 1 && monitor) {
    try { localStorage.setItem('rd-web.monitor.'+monitor, JSON.stringify([next.quality,next.scale])); }
    catch { }
  }
  const restartMic = !!recorder && ($('inputDevice').value !== selectedInput || next.voiceFilter !== previous.voiceFilter);
  const restartSound = !!playback && $('outputDevice').value !== selectedOutput;
  selectedInput = $('inputDevice').value;
  selectedOutput = $('outputDevice').value;
  saveMode($('nextMode').value);
  if (['adaptVideo','videoProfile','bitrateMode','bitrate','fpsLimit','quality','keepFloor']
        .some(key => next[key] !== previous[key])) videoStream.resetControl();
  viewer = next;
  if (previous.corner !== next.corner) resetCorner();
  if (clipOptions.some(key => previous[key] !== next[key])) cancelTransfers();
  syncTransferControls();
  persistViewer();
  closeSettings();
  if (!metaNow) return;
  if (previous.startMax !== next.startMax) {
    if (document.fullscreenElement) beforeFull = next.startMax;
    else maximize(next.startMax);
  }
  if (next.display !== metaNow.selected) {
    pending.display = next.display;
    dropEvents();
  }
  if (previous.resolution !== next.resolution || previous.density !== next.density) {
    lastAttempt = '';
    delete pending.resolution;
    if (next.resolution !== 'auto' && previous.resolution !== next.resolution)
      pending.resolution = next.resolution;
    defaultHint();
    describeResolution();
  }
  if (previous.scale !== next.scale) main.scrollTo(0,0);
  viewportChanged();
  if (restartSound) mute();
  if (gain) gain.gain.value = next.volume / 100;
  if (next.listen !== !!playback) setSound(next.listen);
  quietOutput = $('quiet').checked;
  const enableMic = $('useMic').checked;
  if (restartMic) stopMic();
  if (enableMic !== !!recorder) $('mic').click();
};
let expanded = false, beforeFull = false;
function handleText() {
  const status = (mode === 'protected' ? 'Protected' : 'Normal mode') +
    ($('mic').getAttribute('aria-pressed') === 'true' ? ' · mic on' : '');
  $('restore').setAttribute('aria-label', status + ' · show toolbar');
}
const restore = $('restore');
let cornerTimer;
function resetCorner() {
  clearTimeout(cornerTimer);
  cornerTimer = undefined;
  restore.classList.remove('revealed');
  restore.dataset.corner = viewer.corner;
}
document.addEventListener('pointermove', e => {
  if (restore.hidden || e.pointerType === 'touch' || e.buttons) return;
  const x = viewer.corner.endsWith('left') ? e.clientX : innerWidth - e.clientX;
  const y = viewer.corner.startsWith('top') ? e.clientY : innerHeight - e.clientY;
  const revealed = restore.classList.contains('revealed');
  const limit = revealed ? 48 : 16;
  if (x > limit || y > limit) {
    if (cornerTimer !== undefined || revealed) resetCorner();
  } else if (!revealed && cornerTimer === undefined) {
    cornerTimer = setTimeout(() => restore.classList.add('revealed'), 500);
  }
});
document.addEventListener('pointerdown', e => {
  if (!restore.contains(e.target)) resetCorner();
}, true);
document.documentElement.addEventListener('pointerleave', resetCorner);
document.addEventListener('pointercancel', resetCorner);
window.addEventListener('blur', resetCorner);
window.addEventListener('resize', resetCorner);
document.addEventListener('visibilitychange', resetCorner);
let foldTimer;
function deferFold() {
  clearTimeout(foldTimer);
  if (!expanded || !$('restore').hidden) return;
  foldTimer = setTimeout(() => {
    if (!expanded || !$('settings').hidden || !$('transfer').hidden ||
        $('extra').classList.contains('open') || $('tools').matches(':hover,:focus-within')) return;
    showTools(false);
  }, 3000);
}
$('tools').addEventListener('pointerleave', deferFold);
$('tools').addEventListener('focusout', deferFold);
function showTools(open) {
  resetCorner();
  clearTimeout(foldTimer);
  document.body.classList.toggle('tools-open', open && expanded);
  $('restore').hidden = !expanded || open;
  $('fold').hidden = !expanded;
  if (!open) extra(false);
  else deferFold();
}
function maximize(on) {
  expanded = on;
  document.body.classList.toggle('maximized', on);
  const title = on ? 'Restore' : 'Maximize';
  $('max').setAttribute('aria-label', title);
  $('max').title = title;
  $('max').querySelector('span').textContent = title;
  $('max').querySelector('use').setAttribute('href', on ? '#i-reduce' : '#i-max');
  settings(false);
  transfer(false);
  showTools(false);
}
$('max').onclick = () => { maximize(!expanded); focusRemote(); };
$('restore').onclick = e => {
  showTools(true);
  if (!e.detail) $('view').focus({preventScroll:true});
  else focusRemote();
};
$('fold').onclick = () => { settings(false); transfer(false); showTools(false); focusRemote(); };
let fullRequest = 0;
function releaseEscape() {
  fullRequest++;
  $('sendEscape').hidden = true;
  navigator.keyboard?.unlock?.();
}
document.addEventListener('fullscreenchange', async () => {
  const full = !!document.fullscreenElement;
  const label = full ? 'Exit full screen' : 'Full screen';
  $('full').setAttribute('aria-label', label);
  $('full').querySelector('span').textContent = label;
  if (!full) {
    releaseEscape();
    if (ws && !stopping) maximize(beforeFull);
    return;
  }
  if (!ws || stopping) return;
  beforeFull = expanded;
  maximize(true);
  const request = ++fullRequest;
  let locked = false;
  try {
    if (navigator.keyboard?.lock) {
      await navigator.keyboard.lock(['Escape']);
      locked = true;
    }
  } catch { }
  if (request !== fullRequest || !document.fullscreenElement || !ws || stopping) return;
  $('sendEscape').hidden = locked;
  note(locked ? 'Esc is sent to the remote PC. Hold it to exit full screen.'
              : 'To stay in full screen, use the Esc button in the toolbar.');
});
$('sendEscape').onclick = () => {
  showTools(false);
  focusRemote();
  add('key', codes.Escape, 1);
  add('key', codes.Escape, 0);
};
const remoteCursor = $('remoteCursor');
let position = null, hotspot = [0, 0], movedAt = -Infinity;
function placeCursor(rect) {
  if (canvas.hidden || !position || !remoteCursor.hasAttribute('src')) {
    remoteCursor.hidden = true;
    return;
  }
  const r = rect || canvas.getBoundingClientRect();
  const sx = r.width / canvas.width, sy = r.height / canvas.height;
  const x = r.left + (position.x - hotspot[0]) * sx;
  const y = r.top + (position.y - hotspot[1]) * sy;
  remoteCursor.style.transform = `translate3d(${x}px,${y}px,0) scale(${sx},${sy})`;
  remoteCursor.hidden = false;
}
function cursorUpdate(cursor) {
  if (cursor === undefined) return;
  if (cursor && !cursor.png && position && !remoteCursor.hidden &&
      (performance.now() - movedAt <= 100 ||
       (cursor.x === position.x && cursor.y === position.y))) return;
  if (cursor?.png) {
    remoteCursor.src = 'data:image/png;base64,' + cursor.png;
    hotspot = cursor.hot;
  }
  if (!cursor || !position || performance.now() - movedAt > 100) position = cursor;
  placeCursor();
}
main.addEventListener('scroll', () => placeCursor());
function layout() {
  if (canvas.hidden) return;
  const w = main.clientWidth,
    h = main.clientHeight;
  const sx = w / canvas.width,
    sy = h / canvas.height;
  const view = viewer.scale;
  const ratio = deviceRatio();
  const fitsExactly = view === 'fit' &&
    Math.abs(Math.min(sx, sy) * ratio - 1) * Math.max(canvas.width, canvas.height) < 0.5;
  const nativePixels = view === 'pixel' || fitsExactly;
  canvas.style.imageRendering = nativePixels ? 'pixelated' : '';
  if (nativePixels) {
    const step = [1, 2, 3, 4, 5, 8, 10, 20].find(n =>
      Math.abs(n * ratio - Math.round(n * ratio)) < 1e-5) || 1;
    const box = pixels => Math.max(1, step * Math.floor(pixels / ratio / step));
    const origin = main.getBoundingClientRect();
    const inset = (offset, available, pixels) => {
      const center = offset + Math.max(0, available - pixels / ratio) / 2;
      return Math.max(0, Math.round(center * ratio) / ratio - offset);
    };
    const x = inset(origin.left, w, canvas.width), y = inset(origin.top, h, canvas.height);
    const width = box(canvas.width), height = box(canvas.height);
    const scaleX = canvas.width / ratio / width, scaleY = canvas.height / ratio / height;
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';
    canvas.style.margin = '0';
    canvas.style.transformOrigin = '0 0';
    canvas.style.transform = `translate(${x}px,${y}px) scale(${scaleX},${scaleY})`;
  } else {
    canvas.style.margin = canvas.style.transformOrigin = canvas.style.transform = '';
    const k = { width: sx, fit: Math.min(sx, sy), fill: Math.max(sx, sy) }[view] || Number(view);
    canvas.style.width = (view === 'stretch' ? w : Math.round(canvas.width * k)) + 'px';
    canvas.style.height = (view === 'stretch' ? h : Math.round(canvas.height * k)) + 'px';
  }
  placeCursor();
}
function deviceRatio() {
  return window.devicePixelRatio || 1;
}
function displayPixels() {
  const rect = canvas.getBoundingClientRect(), dpr = deviceRatio();
  const displayWidth = Math.round(rect.width * dpr);
  const displayHeight = Math.round(rect.height * dpr);
  return {displayWidth, displayHeight, dpr, visibleFormat: videoStream.visibleFormat()};
}
function displayLabel(row) {
  const x = Math.round(100 * row.displayWidth / row.width);
  const y = Math.round(100 * row.displayHeight / row.height);
  const scale = x === y ? x + '%' : x + '% × ' + y + '%';
  return 'Display ' + row.displayWidth + ' × ' + row.displayHeight + ' px · ' + scale;
}
function closestMode(modes, width, height, density) {
  const ratio = density === 'device' ? deviceRatio() : Number(density);
  const score = label => {
    const [x, y] = label.split('x').map(Number);
    return 3 * Math.abs(Math.log((x * height) / (y * width))) +
      Math.abs(Math.log((x * y) / (width * height * ratio * ratio)));
  };
  return modes.reduce((a,b) => score(a) <= score(b) ? a : b);
}
function pixelAdvice() {
  const box = $('pixelAdvice'), button = $('recommendSize');
  box.hidden = button.hidden = true;
  if (!metaNow || canvas.hidden) return;
  const current = displayPixels();
  const [width, height] = metaNow.size;
  const isPixel = $('scale').value === 'pixel';
  const automatic = $('resolution').value === 'auto';
  const physical = !metaNow.dynamic && metaNow.modes.length && main.clientWidth && main.clientHeight;
  const target = physical && closestMode(metaNow.modes, main.clientWidth, main.clientHeight,
    automatic ? $('density').value : 'device');
  const [tw, th] = target ? target.split('x').map(Number) : [0,0];
  const enlarged = current.displayWidth > width + 1 || current.displayHeight > height + 1;
  let message = '';
  if (isPixel) {
    message = 'Each remote pixel is shown as one screen pixel. The image may get smaller or need scrolling.';
  } else if (automatic && target) {
    message = 'The resolution that fits this window is ' + tw + ' × ' + th + '. A higher resolution may make text smaller.';
  } else if (enlarged && !automatic) {
    message = 'The screen is scaled up, so text may look blurry. Try Actual pixels 1:1 to see the original.';
    if (tw > width && th > height && $('scale').value === 'fit' && $('display').value === metaNow.selected) {
      if ($('resolution').value === target) {
        message = 'A higher resolution may make text smaller and use more bandwidth.';
      } else {
        button.textContent = 'Use ' + tw + ' × ' + th;
        button.dataset.target = target;
        button.hidden = false;
      }
    }
  }
  box.hidden = !message;
  $('pixelMessage').textContent = message;
}
$('recommendSize').onclick = () => {
  const target = $('recommendSize').dataset.target;
  if (!metaNow?.modes.includes(target) || $('resolution').disabled) return;
  $('resolution').value = target;
  dependencies();
  $('resolution').focus({preventScroll:true});
};
function preferredDensity() {
  const setting = viewer.density;
  if (setting === 'device') return window.devicePixelRatio >= 1.5 ? 2 : 1;
  return Number(setting);
}
function describeResolution() {
  const m = metaNow;
  if (!m) return;
  const exact = m.dynamic && viewer.resolution === 'auto';
  $('densityRow').hidden = $('resolution').value !== 'auto';
  const [width, height] = m.size;
  const density = m.density || 1;
  const source = exact
    ? `Workspace ${width / density} × ${height / density} · ${density}× · video ${width} × ${height} px`
    : 'Remote ' + m.size.join(' × ') + ' px';
  $('size').textContent = canvas.hidden ? source : source + '\n' + displayLabel({
    width, height, ...displayPixels()
  });
  if (!exact) return;
  const w = main.clientWidth,
    h = main.clientHeight;
  const matches = width === w * density && height === h * density;
  $('hint').textContent = matches
    ? preferredDensity() === 2 && density === 1
      ? '2× is not supported, so the same workspace size is shown at 1×.'
      : 'The window matches the remote PC workspace. The original resolution is restored on disconnect.'
    : `Target ${w} × ${h} · if the remote PC can't change it, the current resolution is kept.`;
}
function chooseResolution() {
  if (!metaNow || viewer.resolution !== 'auto' || !metaNow.modes.length) return;
  const w = main.clientWidth,
    h = main.clientHeight;
  if (metaNow.dynamic) {
    describeResolution();
    if (w < 320 || h < 200 || w > 4096 || h > 2160) {
      delete pending.resolution;
      lastAttempt = '';
      $('hint').textContent = 'Supported range is 320 × 200 to 4096 × 2160. Resize the window.';
      return;
    }
    const scale = preferredDensity();
    const target = `auto:${w}x${h}@${scale}`;
    if (
      metaNow.size[0] === w * scale &&
      metaNow.size[1] === h * scale &&
      metaNow.density === scale
    ) {
      delete pending.resolution;
      lastAttempt = '';
    } else if (target !== lastAttempt) {
      lastAttempt = target;
      pending.resolution = target;
    }
    return;
  }
  if (w < 100 || h < 100) return;
  const target = closestMode(metaNow.modes, w, h, viewer.density);
  const attempt = [w, h, target, metaNow.size.join('x')].join('/');
  if (target === metaNow.size.join('x')) {
    lastAttempt = '';
    delete pending.resolution;
  } else if (attempt !== lastAttempt) {
    lastAttempt = attempt;
    pending.resolution = target;
  }
}
function viewportChanged() {
  layout();
  if (metaNow && !$('settings').hidden) {
    describeResolution();
    pixelAdvice();
  }
  clearTimeout(timer);
  timer = setTimeout(chooseResolution, 350);
}
new ResizeObserver(viewportChanged).observe(main);
function watchDensity() {
  const query = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`);
  query.addEventListener(
    'change',
    () => {
      watchDensity();
      viewportChanged();
    },
    { once: true },
  );
}
watchDensity();
window.addEventListener('resize', viewportChanged);
window.visualViewport?.addEventListener('resize', viewportChanged);
document.addEventListener('fullscreenchange', viewportChanged);
$('display').onchange = () => {
  try {
    const pair = JSON.parse(localStorage.getItem('rd-web.monitor.'+$('display').value));
    if (!Array.isArray(pair) || !Number.isInteger(pair[0]) || !hasOption('scale',pair[1])) return;
    $('quality').value = pair[0];
    $('scale').value = pair[1];
    dependencies();
  } catch { }
};
const displayViews = new Map();
function clearDisplayViews() {
  for (const {win, surface} of displayViews.values()) {
    surface.width = 1;
    if (!win.closed) win.close();
  }
  displayViews.clear();
}
function drawDisplay(index, tile) {
  const view = displayViews.get(index);
  if (!view) return;
  if (view.win.closed || !view.surface.isConnected) {
    displayViews.delete(index);
    return;
  }
  view.context.drawImage(canvas,tile.x,tile.y,tile.w,tile.h,0,0,tile.w,tile.h);
}
function openDisplay(index,interactive=false) {
  if (!ws || stopping || background || stalled || panels.length < 2 || !panels[index]) return;
  const current = displayViews.get(index);
  if (current && !current.win.closed) return current.win.focus();
  const tile = panels[index];
  const win = window.open('', '_blank', 'popup,width=' + tile.w + ',height=' + tile.h);
  if (!win) return note('Allow pop-ups for this site in your browser.');
  win.opener = null;
  const doc = win.document;
  doc.title = 'RD Web · ' + metaNow.tiles[index][0] + (interactive ? ' · remote control' : ' · view only');
  Object.assign(doc.body.style, {margin:'0',background:'#10111a',overflow:'hidden'});
  const surface = doc.createElement('canvas');
  surface.width = tile.w;
  surface.height = tile.h;
  Object.assign(surface.style, {width:'100vw',height:'100vh',objectFit:'contain',display:'block'});
  doc.body.append(surface);
  const view = {win, surface, context:surface.getContext('2d')};
  displayViews.set(index,view);
  if (interactive) {
    const field = doc.createElement('textarea');
    field.autocomplete = 'off';
    field.setAttribute('aria-label','Remote keyboard');
    Object.assign(field.style,{position:'fixed',left:'0',bottom:'0',opacity:'0',width:'1px',height:'1px'});
    doc.body.append(field);
    attachTextInput(field);
    field.onpaste = ime.onpaste;
    function move(e) {
      if (displayViews.get(index)!==view || background || stalled) return false;
      const rect = surface.getBoundingClientRect();
      const scale = Math.min(rect.width/tile.w,rect.height/tile.h);
      if (!scale) return false;
      const x = Math.floor((e.clientX-rect.left-(rect.width-tile.w*scale)/2)/scale);
      const y = Math.floor((e.clientY-rect.top-(rect.height-tile.h*scale)/2)/scale);
      if (x<0 || y<0 || x>=tile.w || y>=tile.h) return false;
      add('move',tile.x+x,tile.y+y);
      return true;
    }
    surface.oncontextmenu = e => e.preventDefault();
    surface.onpointermove = move;
    surface.onpointerdown = e => {
      e.preventDefault();
      if (e.button<3 && move(e)) {
        surface.setPointerCapture(e.pointerId);
        field.focus({preventScroll:true});
        add('button',e.button+1,1);
      }
    };
    surface.onpointerup = e => {
      move(e);
      if (e.button<3) add('button',e.button+1,0);
    };
    surface.onwheel = e => wheel(e,move);
    win.onblur = surface.onpointercancel = () => {
      if (displayViews.get(index)===view) {
        add('release');
        composing = false;
        $('preedit').hidden = true;
      }
    };
  }

  win.addEventListener('pagehide', () => {
    surface.width = 1;
    if (displayViews.get(index) === view) displayViews.delete(index);
  }, {once:true});
  drawDisplay(index,tile);
}
function displayButtons() {
  const list = $('displayViews');
  list.replaceChildren();
  list.hidden = panels.length < 2;
  if (list.hidden) return;
  const help = document.createElement('small');
  help.textContent = 'Control windows also send keyboard input after you click the screen. After a mode change, close and reopen separate windows. Hiding this tab closes them.';
  list.append(help);
  metaNow.tiles.forEach(([name],i) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = name + ' · view in new window';
    button.onclick = () => openDisplay(i);
    const control = button.cloneNode();
    control.textContent = name + ' · control in new window';
    control.onclick = () => openDisplay(i,true);
    list.append(button,control);
  });
}
function controls(m) {
  const monitors = m.displays.map(
    (id, i) => new Option(i + 1 + ' · ' + id + (id === m.primary ? ' (primary)' : ''), id),
  );
  if (monitors.length > 1 && !macHost) monitors.unshift(new Option('All monitors', 'all'));
  $('display').replaceChildren(...monitors);
  $('display').value = m.selected;
  const res = $('resolution');
  res.replaceChildren(
    new Option('Original resolution', 'original'),
    new Option(m.dynamic ? 'Auto-fit to window' : 'Nearest supported resolution', 'auto'),
    ...m.modes.map((v) => new Option(v.replace('x', ' × '), v)),
  );
  res.disabled = !m.modes.length;
  if (res.disabled || !hasOption('resolution', viewer.resolution)) viewer.resolution = 'original';
  res.value = viewer.resolution;
  defaultHint();
  describeResolution();
}
function defaultHint() {
  $('hint').textContent = macHost ? 'The Mac server does not support resolution changes.' : $('resolution').disabled
    ? 'Requires a single unrotated display at 100% scale. Sign in again after updating the protection extension.'
    : 'Changing the resolution also changes the on-site screen. The original resolution is restored on disconnect.';
}
let quietOutput = false;
let gain = null, playback = null, heard = null,
  nextPlay = 0,
  recorder = null;
function button(id, active) {
  $(id).setAttribute('aria-pressed', String(active));
  const title = (id === 'sound' ? 'Sound' : 'Mic') + (active ? ' on' : ' off');
  const icon = active ? id : id === 'sound' ? 'mute' : 'off';
  $(id)
    .querySelector('use')
    .setAttribute('href', '#i-' + icon);
  $(id).querySelector('span').textContent = title;
  $(id).setAttribute('aria-label', title);
  if (id === 'mic') {
    $('restore').classList.toggle('live', active);
    $('useMic').checked = active;
    handleText();
  }
  $(id).title = title;
}
function mute() {
  if (playback) playback.close().catch(() => {});
  playback = gain = null;
  nextPlay = 0;
  button('sound', false);
}
$('sound').onclick = () => {
  viewer.listen = !playback;
  persistViewer();
  setSound(viewer.listen);
};
async function setSound(on) {
  if (!on) return mute();
  if (playback) return;
  let context;
  try {
    context = playback = new AudioContext();
    gain = context.createGain();
    gain.gain.value = viewer.volume / 100;
    gain.connect(context.destination);
    const resume = context.resume();
    if (selectedOutput && context.setSinkId) await context.setSinkId(selectedOutput);
    await Promise.race([resume, new Promise(resolve => setTimeout(resolve, 1200))]);
    if (context.state !== 'running') throw Error();
    if (context !== playback) return;
    button('sound', true);
    heard = null;
    setTimeout(() => {
      if (context !== playback || background || stopping) return;
      note(heard === null ? 'No sound was received from the remote PC.' : heard
        ? 'Playing remote sound. If you hear nothing, check this device\'s volume and output device.'
        : 'Sound is connected. The remote PC is not playing anything right now.');
    }, 3000);
  } catch {
    if (context && context !== playback) return;
    mute();
    note('Turn sound on from the toolbar.');
  }
}
function play(data) {
  if (!playback || playback.state !== 'running' || ![1924,3844].includes(data.byteLength)) return;
  const pcm = new Int16Array(data, 4),
    samples = pcm.length / 2,
    buf = playback.createBuffer(2, samples, samples * 50);
  for (let c = 0; c < 2; c++) {
    const dst = buf.getChannelData(c);
    for (let i = 0; i < samples; i++) dst[i] = pcm[2 * i + c] / 32768;
  }
  heard = heard || pcm.some(value => Math.abs(value) > 32);
  const now = playback.currentTime;
  if (nextPlay > now + 0.32) return;
  if (nextPlay < now) nextPlay = now + 0.08;
  const node = playback.createBufferSource();
  node.buffer = buf;
  node.connect(gain);
  const rate = 1 + Math.max(-0.005,Math.min(0.005,(nextPlay-now-0.08)*0.08));
  node.playbackRate.value = rate;
  node.start(nextPlay);
  nextPlay += buf.duration/rate;
  if (stats) stats.audioHz = buf.sampleRate;
}
function stopMic() {
  const r = recorder;
  recorder = null;
  if (r) {
    r.stream?.getTracks().forEach((t) => t.stop());
    r.node?.disconnect();
    r.ctx?.close().catch(() => {});
  }
  button('mic', false);
  if (r && ws && !stopping) label();
}
$('mic').onclick = async () => {
  if (recorder) return stopMic();
  if (policy.microphone === false || background || stalled || !ws || stopping) return;
  if (!isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    note('The microphone requires a trusted HTTPS connection.');
    return;
  }
  const r = (recorder = {});
  try {
    r.ctx = new AudioContext();
    await r.ctx.resume();
    if (recorder !== r) return;
    r.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: viewer.voiceFilter,
        noiseSuppression: viewer.voiceFilter, autoGainControl: viewer.voiceFilter,
        ...(selectedInput ? {deviceId:{exact:selectedInput}} : {}) },
      video: false,
    });
    if (recorder !== r) {
      r.stream.getTracks().forEach((t) => t.stop());
      return;
    }
    r.stream.getAudioTracks()[0].onended = () => {
      if (recorder === r) stopMic();
    };
    await r.ctx.audioWorklet.addModule('/mic.js');
    if (recorder !== r) return;
    r.node = new AudioWorkletNode(r.ctx, 'rd-microphone', { numberOfOutputs: 0 });
    r.node.port.onmessage = (e) => {
      if (
        recorder === r &&
        r.sent &&
        ws?.readyState === 1 &&
        ws.bufferedAmount < 12000 &&
        !stopping
      )
        ws.send(e.data.buffer);
    };
    r.source = r.ctx.createMediaStreamSource(r.stream);
    r.source.connect(r.node);
    button('mic', true);
    audioDevices();
    note('Sending microphone · choose RD Web Microphone in the remote PC app.');
  } catch (error) {
    if (recorder === r) {
      stopMic();
      note(error.name === 'NotAllowedError' ? 'Allow microphone access in the browser site settings.' :
        ['NotFoundError','OverconstrainedError'].includes(error.name) ? 'The selected microphone was not found. Check the input device.' :
        'Check whether the microphone is in use and the HTTPS certificate.');
    }
  }
};

function dropEvents() {
  lastMotion = -Infinity;
  for (const e of events) if (e[0] === 'edit') e[2]?.reject?.();
  events = [];
}
let stalled = false, lastReply = 0, watchdog;
let refreshing = 0, retryVideo = false, lastRestart = -Infinity;
function restartVideo(manual) {
  if (!ws || !gen || stopping || switching || background || refreshing) return;
  refreshing = performance.now();
  retryVideo = manual || refreshing - lastRestart > 30000;
  videoStream.restartReason = manual ? 'manual' : 'freeze';
  videoStream.fallbackReason = manual ? 'manual' : 'freeze';
  videoStream.pendingStats = videoStream.receiveStats?.() ?? null;
  lastRestart = refreshing;
  if (stats) stats.restarts++;
  stalled = true;
  dropEvents();
  events.push(["release", 0, 0]);
  cancelTransfers();
  stopMic();
  videoStream.close(true);
  $('restartVideo').disabled = true;
  $('linkWarning').textContent = 'Reopening video · input paused.';
  $('linkWarning').hidden = false;
}
videoStream.onFreeze = () => restartVideo(false);
$('restartVideo').onclick = () => restartVideo(true);
let stats, serverVersion = '—';
function beginStats() {
  const now = performance.now();
  stats = { restarts: 0, started: now, since: now, paints: videoStream.paints, bytes: 0, samples: [] };
  $('exportStats').disabled = false;
}
function sampleStats(now) {
  if (!stats || !gen || now - stats.since < 1000) return;
  const seconds = (now - stats.since) / 1000;
  const row = {
    firstFrameMs: stats.firstFrameMs, serverVersion, restarts: stats.restarts, elapsed: Math.round((now - stats.started)/1000), mode,
    width: canvas.width, height: canvas.height, ...displayPixels(),
    video: videoStream.streaming ? 'H264' : 'JPEG',
    fps: Math.round((videoStream.paints-stats.paints)/seconds),
    ...videoStream.metrics,
    mediaKbps: videoStream.metrics.kbps ?? null,
    imageKbps: Math.round(stats.bytes*8/seconds/1000),
    kbps: (videoStream.metrics.kbps || 0) + Math.round(stats.bytes*8/seconds/1000),
    inputMs: now - stats.ackAt < 5000 ? stats.inputMs : null,
    audioHz: playback ? stats.audioHz : null,
    audioQueueMs: playback ? Math.max(0,Math.round((nextPlay-playback.currentTime)*1000)) : null,
    responseMs: stats.responseMs, stalled, listening: !!playback, mic: !!recorder?.node,
  };
  stats.bytes = 0;
  stats.paints = videoStream.paints;
  stats.since = now;
  stats.samples.push(row);
  while (stats.samples[0].elapsed <= row.elapsed - 60) stats.samples.shift();
  const summary = row.video + ' · ' + row.fps + ' fps · ' + row.kbps + ' kbps';
  $('statsOverlay').hidden = !viewer.showStats;
  if (viewer.showStats) $('statsOverlay').textContent = summary;
  if ($('settings').hidden || $('diagnostics').hidden) return;
  $('measures').textContent = [
    (mode === 'protected' ? 'Protected mode' : 'Normal mode') + ' · ' + row.elapsed + ' s · ' + row.width + '×' + row.height,
    displayLabel(row) + ' · device ratio ' + row.dpr.toFixed(2) + '×',
    'Showing ' + ({png:'lossless PNG',jpeg:'JPEG',h264:'H.264 video'})[row.visibleFormat],
    'Server ' + serverVersion + ' · ' + summary, 'Screen request response ' + (row.responseMs ?? '—') + ' ms',
    'First frame ' + (row.firstFrameMs ?? '—') + ' ms · restarts ' + row.restarts,
    ...(row.targetKbps ? [
      'Base ' + row.baseKbps + ' → target ' + row.targetKbps + ' kbps · max ' + row.limit + ' fps',
      (row.captureFormat || 'Capture') + ' · wait avg / P95 ' + (row.captureAgeMs ?? '—') + ' / ' + (row.captureAgeP95Ms ?? '—') +
        ' ms · color conversion P95 ' + (row.conversionP95Ms ?? '—') + ' ms · encode P95 ' + (row.encodeP95Ms ?? '—') + ' ms',
      (row.renderer === 'direct' ? 'Direct render' : 'Video element') + (gpuCanvas ? ' · GPU canvas' : ' · CPU canvas') +
        (row.skipDuplicates ? ' · skip duplicates' : '') + ' · patches ' + (row.patches || 0) + ' · direct patches ' + (row.directPatches || 0),
      'Video ' + (row.mediaKbps ?? '—') + ' · images ' + row.imageKbps + ' kbps · receive buffer ' + (row.bufferMs ?? '—') + ' ms',
      'Network ' + row.network + '/4 · decode ' + row.decode + '/4 · jitter ' + (row.jitterMs ?? '—') + ' ms',
      (row.adjustedAt || '') + ' ' + (row.reason || (viewer.adaptVideo ? 'Auto-adjust waiting' : 'Auto-adjust off')),
      'Still refinements ' + (row.refinements || 0) + ' · ' + ({
        waiting:'waiting for still', encoding:'preparing', sent:'sent', network:'waiting for network',
        budget:'skipped (over budget)', unsupported:'unsupported format', off:'off',
      }[row.stillStatus] || '—'),
    ] : []),
    'Video RTT ' + (row.rttMs ?? '—') + ' ms · loss ' + (row.lossPercent ?? '—') + '%',
    'Input RTT ' + (row.inputMs ?? '—') + ' ms · audio queue ' + (row.audioQueueMs ?? '—') + ' ms',
    (row.encoder || 'Video') + ' encode ' + (row.encodeMs ?? '—') + ' ms · decode ' + (row.decodeMs ?? '—') + ' ms · total dropped ' + (row.dropped ?? '—'),
    'Sound ' + (row.listening ? (row.audioHz ? row.audioHz/1000 + ' kHz' : 'on') : 'off') + ' · mic ' + (row.mic ? 'on' : 'off'),
  ].join('\n');
  const peak = Math.max(1,...stats.samples.map(sample => sample.kbps));
  $('rateLabel').textContent = 'Received, last 60 s · peak ' + peak + ' kbps';
  $('rateGraph').replaceChildren(...stats.samples.map(sample => {
    const bar = document.createElement('i');
    bar.style.height = 60*sample.kbps/peak + 'px';
    return bar;
  }));
  $('historyGraph').replaceChildren(...stats.samples.map(sample => {
    const bar = document.createElement('i');
    bar.style.height = Math.min(60,sample.fps) + 'px';
    return bar;
  }));
}
$('exportStats').onclick = () => {
  if (!stats) return;
  const link = document.createElement('a');
  link.download = 'rd-web-diagnostics.json';
  link.href = URL.createObjectURL(new Blob([JSON.stringify(stats.samples)], {type:'application/json'}));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
};
function checkLink(now = performance.now()) {
  if (!ws || stopping || background || !gen) return;
  sampleStats(now);
  const elapsed = now - lastReply;
  if ((elapsed >= 2500 || navigator.onLine === false) && !stalled) {
    clearDisplayViews();
    $('linkWarning').textContent = 'Checking connection · input paused.';
    stalled = true;
    dropEvents();
    cancelTransfers();
    stopMic();
    $('linkWarning').hidden = false;
  }
  if (elapsed > 10000 || (refreshing && now - refreshing > 10000)) {
    note('No response. Disconnecting.');
    ws.close();
  }
}
window.addEventListener('offline', () => checkLink());
window.addEventListener('online', () => {
  if (ws && stalled && !background) note('Network restored · waiting for a new frame.');
});
function linkReply() {
  if (stats?.sent) stats.responseMs = Math.round(performance.now() - stats.sent);
  lastReply = performance.now();
  if (stalled && !refreshing && navigator.onLine !== false) {
    stalled = false;
    $('linkWarning').hidden = true;
    add('release');
    note('Connection restored. Input made during the interruption was not sent.');
  }
}
function add(type, a = 0, b = 0) {
  if (stalled) return;
  if (!ws || !gen || switching || stopping) return;
  if (type === 'move' && events.at(-1)?.[0] === 'move') events.pop();
  if (events.length > 240) {
    dropEvents();
    events.push(['release', 0, 0]);
  }
  events.push([type, a, b]);
  if (type === 'move') {
    const now = performance.now();
    if (now - lastMotion >= 50) scheduleInput();
    else if (!moveTick) moveTick = requestAnimationFrame(flushInput);
    lastMotion = now;
  } else scheduleInput();
}

let lastMotion = -Infinity;
let moveTick = 0, changingDisplay = false, background = false, frameTimer;
function nextFrame(s, delay) {
  if (s !== ws || stopping || background) return;
  clearTimeout(frameTimer);
  frameTimer = setTimeout(() => {
    frameTimer = null;
    if (ws === s && !background) send();
  }, delay);
}
function syncVisibility() {
  if (!ws || ws.readyState !== 1 || stopping || document.hidden === background) return;
  background = document.hidden;
  lastReply = performance.now();
  clearTimeout(frameTimer);
  frameTimer = null;
  if (background) {
    clearDisplayViews();
    refreshing = 0;
    $('restartVideo').disabled = !gen;
    stopMic();
    videoStream.close();
    dropEvents();
    cancelAnimationFrame(moveTick);
    moveTick = 0;
  }
  ws.send(JSON.stringify({background}));
}
let inputQueued = false;
function scheduleInput() {
  if (inputQueued) return;
  inputQueued = true;
  queueMicrotask(() => {
    inputQueued = false;
    flushInput();
  });
}
function flushInput() {
  cancelAnimationFrame(moveTick);
  moveTick = 0;
  if (!ws || ws.readyState !== 1 || !gen || stopping || switching || changingDisplay ||
      background || (activeEdit && !macHost) || ws.bufferedAmount > 65536 || !events.length) return;
  const index = events.findIndex((event) => event[0] === 'edit');
  const msg = { inputOnly: true, generation: gen, events: index < 0 ? events : events.slice(0, index) };
  if (index >= 0 && events[index][1].op === 'commit') {
    msg.edit = events[index][1];
    events = events.slice(index + 1);
  } else {
    if (!msg.events.length) return;
    events = events.slice(msg.events.length);
  }
  const now = performance.now();
  if (stats && (!stats.probe || now - stats.probeAt >= 500)) {
    msg.probe = stats.probe = (stats.probe || 0) % 2147483647 + 1;
    stats.probeAt = now;
  }
  ws.send(JSON.stringify(msg));
  if (videoStream.probeSupported && videoStream.canPatch() && (msg.edit || msg.events.some(([kind, code, down]) =>
      down && (kind === 'key' || (kind === 'button' && code <= 3))))) {
    if (now >= videoStream.probeUntil && frameTimer) nextFrame(ws, 8);
    videoStream.probeUntil = now + 120;
  }
  if (msg.edit && events.length) scheduleInput();
}
function send() {
  if (!ws || ws.readyState !== 1 || stopping || background) return;
  if (!switching && !activeEdit && !events.length && !Object.keys(pending).length &&
      videoStream.shouldProbe(performance.now())) {
    if (stats) stats.sent = performance.now();
    ws.send(JSON.stringify({generation: gen, videoSettings:{tileProbe:true}}));
    return;
  }
  const msg = switching
    ? { switch: true }
    : { generation: gen, events, quality: viewer.quality };
  if (gen && !switching) {
    const index = events.findIndex((event) => event[0] === 'edit');
    if (index !== -1 && macHost && activeEdit) {
      msg.events = events.slice(0, index);
      events = events.slice(index);
    } else if (index !== -1) {
      msg.events = events.slice(0, index);
      msg.edit = events[index][1];
      activeEdit = events[index][2];
      events = events.slice(index + 1);
    } else {
      if (!composing && events.every((e) => e[0] === 'move')) {
        Object.assign(msg, pending);
        pending = {};
      }
      events = [];
    }
    changingDisplay = !!(msg.resolution || msg.display);
    msg.skipUnchanged = !refreshing;
    if (panels.length > 1 && !refreshing && !changingDisplay) msg.changedDisplays = true;

    if (watchRemoteCopy()) msg.pasteEpoch = pasteEpoch;
    if (watchImages()) msg.imageEpoch = imageEpoch;
    if (quietOutput) msg.quiet = true;
    if (playback && viewer.music) msg.music = true;
    Object.assign(msg, { sound: !!playback, mic: !!recorder?.node });
    if (recorder?.node) recorder.sent = true;
  }
  if (stats) stats.sent = performance.now();
  videoStream.request(msg);
  ws.send(JSON.stringify(msg));
}
function clear() {
  clearTimeout(frameTimer);
  frameTimer = null;
  clearDisplayViews();
  refreshing = 0;
  $('restartVideo').disabled = true;
  preferRemotePaste = false;
  videoStream.close();
  changingDisplay = false;
  lastMotion = -Infinity;
  cancelAnimationFrame(moveTick);
  moveTick = 0;
  cancelText();
  extra(false);
  metaNow = null;
  pending = {};
  lastAttempt = '';
  panels = [];
  clearTimeout(timer);
  settings(false);
  if (stopping || !ws) {
    quietOutput = false;
    mute();
    stopMic();
    maximize(false);
    document.body.classList.remove('connected');
    $('resolution').replaceChildren();
    if (document.fullscreenElement) {
      releaseEscape();
      document.exitFullscreen().catch(() => {});
    }
  }
  remoteCursor.hidden = true;
  if (stopping || !ws) remoteCursor.removeAttribute('src');
  position = null;
  movedAt = -Infinity;
  canvas.hidden = true;
  canvas.width = 1;
  canvas.height = 1;
  $('tools').hidden = true;
  gen = 0;
  events = [];
}
function end() {
  if (!ws || stopping) return;
  stopping = true;
  clear();
  note('Disconnecting');
  if (ws.readyState === 1) ws.send('{"end":true}');
  else ws.close();
}
function label() {
  handleText();
  const secure = mode === 'protected';
  $('badge').classList.toggle('secure', secure);
  $('badge').textContent = secure ? 'On-site protected' : 'Normal · shared on-site';
  $('switch').hidden = secure || !canProtect;
  note(
    secure ? 'On-site F12 = emergency release · stays on while connected' : 'The on-site user can also see and use the screen.',
  );
}
async function render(data, s) {
  const view = new DataView(data),
    n = view.getUint32(0);
  const meta = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 8, n)));
  let offset = 8 + n;
  if (meta.still) {
    if (!meta.probe) videoStream.update(meta.rtc);
    cursorUpdate(meta.cursor);
    receiveCopy(meta.remoteCopy, s);
    receiveImage(meta.newImage, s);
    if (meta.edit && !switching) handleEdit(meta.edit);
    const paints = videoStream.paints, peer = videoStream.pc;
    if (meta.stillRect && meta.stillParent !== undefined &&
        meta.stillParent !== videoStream.stillBase) {
      videoStream.close(true);
      return false;
    }
    const blob = new Blob([new Uint8Array(data, offset)],
      {type:meta.still === 'png' ? 'image/png' : 'image/jpeg'});
    let img, url, bitmap;
    try {
      if (meta.directPatch && window.createImageBitmap) {
        try { bitmap = await createImageBitmap(blob); } catch { }
      }
      if (bitmap) img = bitmap;
      else {
        img = new Image();
        img.src = url = URL.createObjectURL(blob);
        await img.decode();
      }
      const w = img.naturalWidth ?? img.width, h = img.naturalHeight ?? img.height;
      if (ws === s && !stopping && !switching && viewer.refineStill && videoStream.streaming &&
          peer === videoStream.pc && gen === meta.generation && paints === videoStream.paints &&
          (meta.stillRect ? (w === meta.stillRect[2]-meta.stillRect[0] &&
            h === meta.stillRect[3]-meta.stillRect[1]) :
            w === canvas.width && h === canvas.height)) {
        if (meta.directPatch) {
          videoStream.paintDirect(img, meta);
          return false;
        }
        videoStream.refinement = {img, format: meta.still, base: meta.stillBase, parent: meta.stillParent, rect: meta.stillRect};
      }
    } catch { }
    finally {
      bitmap?.close();
      if (url) URL.revokeObjectURL(url);
    }
    return false;
  }
  const tiles = await Promise.all(
    meta.tiles.map(async ([id, x, y, w, h, length]) => {
      if (!length) {
        if (gen !== meta.generation) throw Error('missing baseline');
        return { x, y, w, h };
      }
      const blob = new Blob([new Uint8Array(data, offset, length)], { type: 'image/jpeg' });
      offset += length;
      const url = URL.createObjectURL(blob),
        img = new Image();
      try {
        img.src = url;
        await img.decode();
        return { img, x, y, w, h };
      } finally {
        URL.revokeObjectURL(url);
      }
    }),
  );
  if (ws !== s || stopping) return;
  if (gen !== meta.generation) {
    const first = !document.body.classList.contains('connected');
    const missingDisplay = first && viewer.display && viewer.display !== 'all' &&
      !meta.displays.includes(viewer.display);
    clearDisplayViews();
    gen = meta.generation;
    refreshing = 0;
    $('restartVideo').disabled = false;
    events = events.filter((event) => event[0] !== 'move' && event[0] !== 'button');
    [canvas.width, canvas.height] = meta.size;
    metaNow = meta;
    panels = tiles.map(({x,y,w,h})=>({x,y,w,h}));
    displayButtons();
    controls(meta);
    if (!background) videoStream.start(meta);
    document.body.classList.add('connected');
    $('welcome').hidden = true;
    $('tools').hidden = false;
    canvas.hidden = false;
    ime.hidden = false;
    if (first) {
      if (stats) stats.firstFrameMs = Math.round(performance.now()-stats.started);
      maximize(viewer.startMax);
      if (viewer.display && hasOption('display', viewer.display) && viewer.display !== meta.selected)
        pending.display = viewer.display;
      if (!['auto','original'].includes(viewer.resolution)) pending.resolution = viewer.resolution;
      if (viewer.listen) setSound(true);
    }
    label();
    if (missingDisplay) note('The saved monitor was not found, so the primary monitor is shown.');
    viewportChanged();
    main.scrollTo(0, 0);
    if (!composing && $('transfer').hidden && $('settings').hidden) focusRemote();
  }
  cursorUpdate(meta.cursor);
  receiveCopy(meta.remoteCopy, s);
  receiveImage(meta.newImage, s);
  videoStream.update(meta.rtc);
  if (meta.edit && !switching) handleEdit(meta.edit);
  if (meta.warning) note(messageFor(meta.warning));
  if (videoStream.streaming) return;
  tiles.forEach((tile,i) => {
    if (!tile.img) return;
    ctx.drawImage(tile.img,tile.x,tile.y,tile.w,tile.h);
    drawDisplay(i,tile);
  });
  if (refreshing && !videoStream.fallback && !background) {
    refreshing = 0;
    $('restartVideo').disabled = false;
    if (retryVideo) videoStream.start(meta);
  }
}
function requireLogin(message = '') {
  $('beforeSettings').disabled = false;
  $('signIn').disabled = $('username').disabled = $('password').disabled = false;
  $('signIn').querySelector('span').textContent = 'Sign in and connect';
  $('password').value = '';
  $('loginError').textContent = message;
}
$('login').onsubmit = async (e) => {
  e.preventDefault();
  if (ws || $('signIn').disabled) return;
  settings(false);
  $('beforeSettings').disabled = true;
  $('signIn').disabled = $('username').disabled = $('password').disabled = true;
  $('signIn').querySelector('span').textContent = 'Checking…';
  $('loginError').textContent = '';
  try {
    const response = await fetch('/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-RD-Protocol':'2' },
      redirect: 'error',
      body: JSON.stringify({username: $('username').value, password: $('password').value}),
    });
    if (!response.ok) {
      requireLogin(response.status === 409 ? 'The server has changed. Reload the page and sign in again.' :
        response.status === 429 ? 'Try again shortly. This can take up to 1 minute.' :
        response.status === 401 ? 'Check your username and password.' : 'The sign-in request could not be processed.');
      return;
    }
    const data = await response.json();
    if (!data.ticket) throw Error();
    if (data.protocol && data.protocol !== '2') return requireLogin('Reload the page.');
    serverVersion = data.version || '—';
    $('password').value = '';
    connect(preferredMode, data.ticket);
  } catch {
    requireLogin('Check the server connection.');
  }
};
function connect(kind, ticket) {
  stopping = false;
  switching = false;
  mode = kind;
  $('signIn').querySelector('span').textContent = 'Connecting…';
  $('badge').textContent = 'Connecting';
  note('Connecting to the remote screen.');
  let problem = '';
  const s = new WebSocket(
    'wss://' + location.host + '/session/' + kind, ['rd-web',ticket],
  );
  ws = s;
  lastReply = performance.now();
  lastRestart = -Infinity;
  beginStats();
  watchdog = setInterval(checkLink, 250);
  s.binaryType = 'arraybuffer';
  background = false;
  s.onopen = () => {
    send();
    syncVisibility();
  };
  s.onmessage = async (e) => {
    if (ws !== s || stopping) return;
    if (e.data === 'unchanged' || e.data === 'resumed' ||
        (typeof e.data === 'string' && e.data.startsWith('{'))) linkReply();
    if (e.data === 'resumed') {
      if (!background) {
        if (metaNow && !switching) {
          videoStream.restartReason = 'resume';
          videoStream.start(metaNow);
        }
        if (gen && $('transfer').hidden && $('settings').hidden) focusRemote();
        nextFrame(s, 0);
      }
      return;
    }
    if (typeof e.data === 'string') {
      if (e.data.startsWith('{')) {
        const info = JSON.parse(e.data);
        if (info.probe) {
          nextFrame(s, 6);
          return;
        }
        cursorUpdate(info.cursor);
        receiveCopy(info.remoteCopy, s);
        receiveImage(info.newImage, s);
        videoStream.update(info.rtc);
        if (info.edit && !switching) handleEdit(info.edit);
        changingDisplay = false;
        nextFrame(s, videoStream.shouldProbe(performance.now()) ? 6 : 70);
        return;
      }
      if (e.data === 'unchanged') {
        changingDisplay = false;
        nextFrame(s, 15);
        return;
      }
      if (e.data.startsWith('input-ack:')) {
        if (stats && Number(e.data.slice(10)) === stats.probe) {
          stats.ackAt = performance.now();
          stats.inputMs = Math.round(stats.ackAt - stats.probeAt);
        }
        return;
      }
      if (e.data.startsWith('input-error:')) {
        note(messageFor(e.data.slice(12)));
        return;
      }
      if (e.data === 'output-error') {
        quietOutput = $('quiet').checked = false;
        note('Could not change the mute setting. Check the on-site output.');
        return;
      }
      if (e.data === 'audio-error') {
        mute();
        note('Audio output on the remote PC is unavailable.');
        return;
      }
      if (e.data === 'mic-error') {
        stopMic();
        note('The virtual microphone on the remote PC is unavailable.');
        return;
      }
      if (e.data === 'protected') {
        mode = 'protected';
        switching = false;
        clear();
        return;
      }
      problem = e.data.startsWith('error:') ? messageFor(e.data.slice(6)) : e.data;
      note(problem);
      return;
    }
    if (new DataView(e.data).getUint32(0) === 0x52446175) {
      play(e.data);
      return;
    }
    try {
      const painted = await render(e.data, s);
      if (ws === s && stats) {
        stats.bytes += e.data.byteLength;
        if (painted !== false) videoStream.paints++;
      }
      if (ws === s) linkReply();
    } catch {
      problem = 'Could not read the screen.';
      end();
      return;
    }
    if (ws === s) {
      changingDisplay = false;
      nextFrame(s, 15);
    }
  };
  s.onerror = () => (problem = 'Check the server connection and sign in again.');
  s.onclose = () => {
    if (ws !== s) return;
    clearInterval(watchdog);
    stats = null;
    $('measures').textContent = 'Measurement starts after connecting.';
    $('statsOverlay').hidden = $('exportStats').disabled = true;
    $('rateGraph').replaceChildren();
    $('historyGraph').replaceChildren();
    stalled = false;
    $('linkWarning').hidden = true;
    ws = null;
    clear();
    $('welcome').hidden = false;
    $('badge').textContent = 'Disconnected';
    requireLogin(problem);
    note(problem || 'Disconnected.');
  };
}
$('switch').onclick = () => {
  switching = true;
  dropEvents();
  note('Starting on-site protection.');
};
$('end').onclick = end;
$('super').onclick = () => {
  add('key', 133, 1);
  if (macHost) {
    add('key', codes.Space, 1);
    add('key', codes.Space, 0);
  }
  add('key', 133, 0);
  focusRemote();
};
$('full').onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    note('Use your browser\'s full screen feature.');
  }
  focusRemote();
};
canvas.addEventListener('pointerdown', (e) => {
  e.preventDefault();
  settings(false);
  transfer(false);
  showTools(false);
});
canvas.oncontextmenu = (e) => e.preventDefault();
function pointer(e) {
  const r = canvas.getBoundingClientRect(),
    w = canvas.width,
    h = canvas.height;
  const x = Math.floor(((e.clientX - r.left) * w) / r.width),
    y = Math.floor(((e.clientY - r.top) * h) / r.height);
  if (!panels.some((t) => x >= t.x && y >= t.y && x < t.x + t.w && y < t.y + t.h)) return false;
  if (x < 0 || x >= w || y < 0 || y >= h) return false;
  if (remoteCursor.hasAttribute('src')) {
    movedAt = performance.now();
    position = {x, y};
    placeCursor(r);
  }
  add('move', x, y);
  return true;
}
canvas.onpointermove = pointer;
canvas.onpointerdown = (e) => {
  if (e.button < 3 && pointer(e)) {
    focusRemote();
    canvas.setPointerCapture(e.pointerId);
    add('button', e.button + 1, 1);
  }
};
canvas.onpointerup = (e) => {
  pointer(e);
  if (e.button < 3) add('button', e.button + 1, 0);
};
let wheelDelta = 0, wheelTime = 0, wheelButton;
canvas.onwheel = e => wheel(e,pointer);
function wheel(e,move) {
  e.preventDefault();
  if (!move(e)) return;
  const n = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? (e.deltaX < 0 ? 6 : 7) : e.deltaY < 0 ? 4 : 5;
  if (n !== wheelButton || e.timeStamp - wheelTime > 180) wheelDelta = 0;
  wheelTime = e.timeStamp;
  wheelButton = n;
  const distance = Math.max(Math.abs(e.deltaX), Math.abs(e.deltaY));
  wheelDelta += e.deltaMode ? Math.ceil(distance / 3) : distance / 48;
  const steps = Math.min(6, Math.floor(wheelDelta));
  wheelDelta %= 1;
  for (let i = 0; i < steps; i++) {
    add('button', n, 1);
    add('button', n, 0);
  }
};
const ime = $('ime');
const appleKeyboard = /Mac|iPhone|iPad|iPod/i.test(navigator.userAgentData?.platform || navigator.platform);
let preferRemotePaste = false, pasteEpoch = 1;
function resetPasteSource() {
  preferRemotePaste = false;
  pasteEpoch++;
}
function watchRemoteCopy() {
  return viewer.share && !viewer.remoteCtrl && document.hasFocus() &&
    !document.hidden && !background && !stopping && !switching;
}
function receiveCopy(epoch, session) {
  if (epoch === pasteEpoch && session === ws && watchRemoteCopy()) preferRemotePaste = true;
}
const tracksClientCopy = !!navigator.clipboard && 'onclipboardchange' in navigator.clipboard;
if (tracksClientCopy) {
  navigator.clipboard.addEventListener('clipboardchange', () => {
    if (ws && !stopping && viewer.share && !viewer.remoteCtrl) resetPasteSource();
  });
} else {
  window.addEventListener('blur', resetPasteSource);
  document.addEventListener('visibilitychange', resetPasteSource);
}
let transfers = new AbortController();
function allows(kind) {
  return viewer.share && (kind === 'files' ? viewer.shareFiles :
    kind === 'image/png' ? viewer.shareImages : kind === 'text/plain' && viewer.shareText);
}
function cancelTransfers() {
  transfers.abort();
  transfers = new AbortController();
  resetImages();
  resetPasteSource();
  events = events.filter(event => {
    if (event[0] !== 'edit' || event[1].op === 'commit') return true;
    event[2]?.reject?.();
    return false;
  });
  if (activeEdit?.fields) activeEdit.reject();
  transfer(false);
  if (!allows('files')) {
    saveDirectory = null;
    $('folder').textContent = 'Choose save folder on this device';
  }
}
function syncTransferControls() {
  $('clipboard').title = viewer.share ? 'Clipboard' : 'Clipboard off · open settings';
  $('clipboard').classList.toggle('inactive', !viewer.share);
  $('pasteImage').hidden = !allows('image/png');
  $('folder').hidden = !window.showDirectoryPicker || !allows('files');
  $('dropHint').hidden = !allows('files');
  $('plain').hidden = $('plain').disabled = $('paste').hidden = !allows('text/plain');
  $('shortcutHint').textContent = macHost
    ? viewer.remoteCtrl || !viewer.share
      ? '⌘C / ⌘V work only inside the remote Mac. The Windows key is also sent as ⌘.'
      : 'Use ' + (appleKeyboard ? '⌘C / ⌘V' : 'Ctrl+C / Ctrl+V') + ' to copy between devices. Paste uses whichever side copied most recently.' +
        (appleKeyboard ? '' : ' With nothing selected, Ctrl+C is sent as is.')
    : viewer.remoteCtrl
    ? 'Ctrl+C / Ctrl+V work only inside Ubuntu.' + (appleKeyboard ? ' Use ⌘C / ⌘V to copy to and from the Mac.' : '')
    : 'Ctrl+V pastes from whichever side copied most recently.' +
      (tracksClientCopy ? '' : ' After returning from another app or tab, this device\'s clipboard takes priority.') +
      (appleKeyboard ? ' Content copied on the Mac can be sent directly with ⌘V.' : '');
}
syncTransferControls();
let composing = false,
  activeEdit = null,
  copying = false;
function focusRemote() {
  ime.focus({ preventScroll: true });
}
canvas.onfocus = focusRemote;
function transfer(open) {
  $('transfer').hidden = !open;
  $('clipboard').setAttribute('aria-expanded', String(open));
  if (open) {
    settings(false);
    if (expanded) showTools(true);
    ($('plain').disabled ? $('closeTransfer') : $('plain')).focus();
  } else {
    $('plain').value = '';
    $('received').replaceChildren();
    deferFold();
  }
}
$('clipboard').onclick = () => {
  if (!viewer.share) return settings(true, 'sharing');
  transfer($('transfer').hidden);
  if ($('transfer').hidden) focusRemote();
};
$('closeTransfer').onclick = () => {
  transfer(false);
  focusRemote();
};
function cancelText() {
  cancelTransfers();
  if (activeEdit?.reject) activeEdit.reject();
  dropEvents();
  activeEdit = null;
  $('fileProgress').hidden = true;
  $('fileList').replaceChildren();
  copying = uploading = false;
  saveDirectory = null;
  $('folder').textContent = "Choose save folder on this device";
  composing = false;
  ime.hidden = true;
  ime.value = '';
  $('preedit').hidden = true;
  $('preedit').textContent = '';
  transfer(false);
}
function queueEdit(op, text = '', response = {}) {
  if (
    stalled ||
    !gen ||
    !ws ||
    switching ||
    stopping ||
    new TextEncoder().encode(text).length > 8192 ||
    JSON.stringify(text).length > 20000
  ) {
    note('The text could not be sent. Split it into pieces of 8 KiB or less.');
    response.reject?.();
    return;
  }
  const last = events.at(-1);
  if (
    op === 'commit' &&
    last?.[0] === 'edit' &&
    last[1].op === 'commit' &&
    last[1].text.length + text.length <= 8
  ) {
    last[1].text += text;
  } else if (events.length < 240) events.push(['edit', { op, text, ...response.fields }, response]);
  else {
    response.reject?.();
    note('The input queue is full.');
  }
  if (op === 'commit') scheduleInput();
}
function showText(text) {
  transfer(true);
  $('plain').value = text;
  $('plain').select();
  note('Text selected. Copy it with ⌘C or Ctrl+C.');
}
function handleEdit(result) {
  const response = activeEdit;
  activeEdit = null;
  if (result.error) {
    response?.reject?.(Object.assign(Error(), { reason: messageFor(result.error) }));
    note(messageFor(result.error));
    return;
  }
  if (response?.fields) return response.resolve(result);
  if (result.text !== undefined) {
    if (response?.resolve) response.resolve(result.text);
    else if (!$('transfer').hidden) showText(result.text);
  }
}
let uploading = false, saveDirectory = null;
function command(op, fields = {}) {
  return new Promise((resolve, reject) =>
    queueEdit(op, '', { resolve, reject, fields }));
}
async function exchange(session, id, body) {
  if (!viewer.share || !session || session !== ws || stopping) throw Error();
  const response = await fetch(body ? '/upload' : '/download', {
    method: 'POST', headers: { 'X-RD-Transfer': id }, body, cache: 'no-store', signal: transfers.signal,
  });
  if (!response.ok || session !== ws || stopping) throw Error();
  return response;
}
let pauseUntil = 0, pacing = 0;
function pauseFiles(paused) {
  pauseUntil = paused ? performance.now() + 60000 : 0;
  $('pauseFiles').textContent = paused ? 'Resume' : 'Pause';
}
$('pauseFiles').onclick = () => pauseFiles(!pauseUntil);
function beginFiles(names, pausable) {
  pauseFiles(false);
  pacing = 0;
  $('pauseFiles').hidden = !pausable;
  const rows = names.map(name => {
    const row = document.createElement('li');
    row.textContent = name + ' · waiting';
    $('fileList').prepend(row);
    return status => { row.textContent = name + ' · ' + status; };
  });
  while ($('fileList').children.length > 64) $('fileList').lastChild.remove();
  return rows;
}
async function paceFiles(bytes, signal) {
  while (pauseUntil > performance.now() || pacing > performance.now()) {
    signal.throwIfAborted();
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  if (pauseUntil) pauseFiles(false);
  signal.throwIfAborted();
  const rate = Number($('transferRate').value);
  pacing = rate ? performance.now() + bytes*1000/(rate*1048576) : 0;
}
let downloading = false;
async function downloadFile(file, directory, signal) {
  if (signal.aborted || downloading || uploading) throw Error('busy');
  downloading = true;
  const [record] = beginFiles([file.name],!!(directory && file.chunks && crypto.subtle));
  const started = performance.now();
  const panel = $('fileProgress');
  let frame;
  const show = sent => {
    const speed = sent*1000 / Math.max(performance.now()-started,1);
    const percent = file.size ? Math.floor(sent*100/file.size) : 100;
    record(percent + '%');
    panel.hidden = false;
    panel.firstElementChild.textContent = 'Download · ' + file.name + ' · ' + percent +
      '% · ' + (sent/1048576).toFixed(1) + ' / ' + (file.size/1048576).toFixed(1) +
      ' MiB · ' + (speed/1048576).toFixed(1) + ' MiB/s' +
      (speed ? ' · about ' + Math.ceil((file.size-sent)/speed) + ' s left' : '');
  };
  const headers = {'X-RD-Transfer':file.id};
  const cancel = () => fetch('/cancel', {method:'POST', headers}).catch(() => {});
  signal.addEventListener('abort', cancel, {once:true});
  try {
    show(0);
    if (directory) {
      if (await saveFile(directory, file, signal, show) === 'skip') {
        record('skipped');
        return;
      }
    } else {
      frame = document.createElement('iframe');
      frame.name = 'rd-save-' + Math.random().toString(36).slice(2);
      frame.hidden = true;
      document.body.append(frame);
      const form = document.createElement('form');
      form.action = '/save';
      form.method = 'post';
      form.target = frame.name;
      const token = document.createElement('input');
      token.type = 'hidden';
      token.name = 'token';
      token.value = file.id;
      form.append(token);
      document.body.append(form);
      form.submit();
      form.remove();
      for (;;) {
        await new Promise(resolve => setTimeout(resolve, 300));
        const response = await fetch('/progress', {method:'POST',headers,signal});
        if (!response.ok) throw Error();
        const state = await response.json();
        if (state.state === 'pending' && performance.now()-started < 12000) continue;
        if (!['active','done'].includes(state.state)) throw Error();
        show(state.sent);
        if (state.state === 'done') break;
      }
    }
    record(directory ? 'saved' : 'sent to browser');
    note(directory ? 'Saved to the selected folder.' : 'Sent to the browser. Check your downloads.');
  } catch (err) {
    record(signal.aborted ? 'canceled' : 'failed');
    throw err;
  } finally {
    pauseFiles(false);
    signal.removeEventListener('abort',cancel);
    frame?.remove();
    downloading = false;
    panel.hidden = true;
  }
}
async function saveChunks(file, stream, signal, show) {
  const session = ws;
  const request = offset => fetch('/download', {
    method:'POST', cache:'no-store', signal:offset === 'close' ? undefined : signal,
    headers:{'X-RD-Transfer':file.id, 'X-RD-Offset':String(offset)}
  });
  let saved = 0;
  try {
    while (saved < file.size) {
      await paceFiles(Math.min(file.size-saved,4*1048576),signal);
      let data;
      for (let attempt = 0; ; attempt++) {
        signal.throwIfAborted();
        if (!session || session !== ws || stopping || !allows('files')) throw Error();
        try {
          const response = await request(saved);
          if (!response.ok && response.status < 500) throw new RangeError();
          if (!response.ok) throw Error();
          data = await response.arrayBuffer();
          if (data.byteLength !== Math.min(file.size-saved,4*1048576)) throw Error();
          const hash = await crypto.subtle.digest('SHA-256',data);
          const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2,'0')).join('');
          if (digest !== response.headers.get('X-RD-Digest')) throw Error();
          break;
        } catch (err) {
          if (attempt >= 2 || err instanceof RangeError || signal.aborted) throw err;
          await new Promise(resolve => setTimeout(resolve,400*(attempt+1)));
        }
      }
      signal.throwIfAborted();
      if (session !== ws || stopping) throw Error();
      await stream.write(data);
      saved += data.byteLength;
      show(saved);
    }
  } finally {
    await request('close').catch(()=>{});
  }
}
async function saveFile(directory, file, signal, show) {
  const dot = file.name.lastIndexOf('.');
  for (let i = 0; i < 1000; i++) {
    const suffix = dot > 0 ? dot : file.name.length;
    const name = i ? file.name.slice(0, suffix) + ' (' + i + ')' + file.name.slice(suffix) : file.name;
    try {
      await directory.getFileHandle(name);
      if ($('conflict').value === 'skip') return 'skip';
      continue;
    } catch (e) {
      if (e.name !== 'NotFoundError') throw e;
    }
    if (signal.aborted) throw Error();
    const handle = await directory.getFileHandle(name, { create: true });
    const stream = await handle.createWritable();
    let bytes = 0;
    try {
      if (file.chunks && file.size && crypto.subtle) {
        await saveChunks(file, stream, signal, show);
        signal.throwIfAborted();
        await stream.close();
        return;
      }
      const response = await exchange(ws, file.id);
      const reader = response.body.getReader();
      for (;;) {
        const {value,done} = await reader.read();
        if (done) break;
        signal.throwIfAborted();
        await stream.write(value);
        bytes += value.byteLength;
        show(bytes);
      }
      if (bytes !== file.size) throw Error();
      await stream.close();
      await fetch('/progress', {method:'POST',headers:{'X-RD-Transfer':file.id}}).catch(() => {});
    } catch (error) {
      await stream.abort().catch(() => {});
      throw error;
    }
    return;
  }
  throw Error();
}
function offer(label, action) {
  transfer(true);
  const button = document.createElement('button');
  button.textContent = label;
  button.onclick = async () => {
    try {
      await action();
      button.remove();
      if (!$('received').childElementCount) {
        transfer(false);
        focusRemote();
      }
    } catch { note('Check the browser\'s clipboard or download permissions.'); }
  };
  $('received').append(button);
}
let imageEpoch = 1, imageSequence = 0, imageTimer;
function toast(message) {
  const toast = $('imageToast');
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(imageTimer);
  imageTimer = setTimeout(() => { toast.hidden = true; }, 3000);
}
function watchImages() {
  return permitted('download','image/png') && allows('image/png') && viewer.autoImage && !viewer.remoteCtrl && document.hasFocus() &&
    !document.hidden && !background && !stopping && !switching;
}
function resetImages() {
  $('imageToast').hidden = true;
  imageEpoch++;
  imageSequence++;
  $('retryImage')?.remove();
}
window.addEventListener('blur', resetImages);
document.addEventListener('visibilitychange', resetImages);

async function receiveImage(image, session) {
  if (!image || image.epoch !== imageEpoch || !watchImages() || copying || uploading) return;
  const seq = ++imageSequence;
  const current = () => session === ws && seq === imageSequence && watchImages() && !copying && !uploading;
  $('retryImage')?.remove();
  try {
    if (image.error) throw Error();
    const response = await exchange(session,image.id);
    const png = new Blob([await response.blob()], {type:'image/png'});
    if (!current()) return;
    const write = () => navigator.clipboard.write([new ClipboardItem({'image/png':png})]);
    try {
      await write();
      if (current()) note('Copied the ' + hostName + ' image to this device\'s clipboard.');
    } catch {
      if (!current()) return;
      offer('Copy image to this device', async () => {
        if (!current()) return;
        await write();
        note('Image copied.');
      });
      $('received').lastElementChild.id = 'retryImage';
      note('The browser blocked automatic copying. Click the copy image button.');
    }
  } catch {
    if (current()) note('Auto-copy failed · try Copy remote clipboard again from the Clipboard menu.');
  }
}
async function copySelection(op = 'selection', interrupt = false) {
  if (!viewer.share || copying) return;
  const {signal} = transfers;
  const kinds = ['files', 'image/png', 'text/plain'].filter(kind => allows(kind) && permitted('download',kind));
  if (!kinds.length) return note('The server has restricted receiving the clipboard.');
  imageSequence++;
  copying = true;
  const session = ws, dest = saveDirectory;
  $('received').replaceChildren();
  const seq = imageSequence;
  let nothing = false;
  const data = command(op, {kinds, ...(viewer.rich && {rich:true}), ...(interrupt && {interrupt})}).then(async ({ kind, files, html }) => {
    nothing = kind === 'none';
    if (signal.aborted || !allows(kind)) throw Error();
    if (kind === 'files') return {kind, result:files};
    const result = [];
    for (const file of files) {
      const response = await exchange(session, file.id);
      const blob = await response.blob();
      if (session !== ws || stopping || signal.aborted) throw Error();
      result.push({ file, blob: blob.slice(0, blob.size, kind) });
    }
    if (kind === 'text/plain' && viewer.rich && html) {
      const response = await exchange(session,html);
      result[0].html = new Blob([await response.blob()],{type:'text/html'});
    }
    if (seq !== imageSequence || session !== ws || signal.aborted) throw Error();
    return { kind, result };
  });
  const text = data.then(({kind, result}) => {
    if (signal.aborted || kind !== 'text/plain') throw Error();
    return result[0].blob;
  });
  text.catch(() => {});
  let write;
  try {
    if (allows('text/plain') && !viewer.rich) write = navigator.clipboard.write([new ClipboardItem({ 'text/plain': text })]).then(() => true, () => false);
  } catch { write = false; }
  try {
    const { kind, result } = await data;
    const written = await write;
    if (session !== ws || stopping || signal.aborted || seq !== imageSequence) return;
    if (kind === 'files') {
      for (const file of result) {
        if (session !== ws || signal.aborted) return;
        if (dest || result.length === 1) await downloadFile(file,dest,signal);
        else offer('Download · ' + file.name, () => downloadFile(file,null,signal));
      }
    } else {
      const blob = result[0].blob;
      const copy = () => {
        if (session !== ws || signal.aborted || seq !== imageSequence) throw Error();
        const formats = { [kind]: blob };
        if (result[0].html) formats['text/html'] = result[0].html;
        return navigator.clipboard.write([new ClipboardItem(formats)]);
      };
      try {
        if (!written) await copy();
        note('Copied to this device\'s clipboard.');
      } catch {
        if (signal.aborted) return;
        if (kind === 'text/plain') {
          const value = await blob.text();
          if (!signal.aborted) showText(value);
        }
        else {
          note('Click the copy image button to let the browser copy it.');
          offer('Copy image to this device', async () => {
            await copy();
            note('Copied the image to this device\'s clipboard.');
          });
        }
      }
    }
  } catch (error) { if (session === ws && !signal.aborted && !nothing) note(error?.reason || 'Copy failed · check the lock state and the selection.'); }
  finally { if (session === ws) copying = false; }
}
$('abortFiles').onclick = () => {
  cancelTransfers();
  note('Transfer stopped. Files already saved are kept.');
};
async function uploadFile(session, token, blob, progress, signal) {
  const chunkSize = 4 * 1048576;
  let offset = 0;
  do {
    if (signal.aborted || ws !== session || stopping) throw Error();
    const body = blob.slice(offset, offset + chunkSize);
    await paceFiles(body.size,signal);
    const hash = await crypto.subtle.digest('SHA-256', await body.arrayBuffer());
    const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2,'0')).join('');
    const headers = {'X-RD-Transfer':token, 'X-RD-Offset':String(offset),
      'X-RD-Total':String(blob.size), 'X-RD-Digest':digest};
    for (let attempt = 0; ; attempt++) {
      try {
        const res = await fetch('/upload',{method:'POST',headers,body,signal,cache:'no-store'});
        if (res.ok) break;
        if (res.status < 500 || res.status === 507) throw new RangeError(String(res.status));
        throw Error();
      } catch (error) {
        if (attempt >= 2 || signal.aborted || error instanceof RangeError || ws !== session) throw error;
        await new Promise(resolve => setTimeout(resolve, 400 * (attempt+1)));
      }
    }
    offset += body.size;
    progress(offset);
  } while (offset < blob.size);
}
async function sendBlobs(blobs, kind, drop = false, parents = []) {
  if (!ws || !gen || stopping || stalled || !blobs.length) return;
  if (!permitted('upload',kind)) return note('The server has restricted sending this type.');
  if (!allows(kind)) return note('Sending this type is turned off in clipboard settings.');
  const {signal} = transfers;
  if (!drop) resetPasteSource();
  if (uploading || downloading) return note('Try again after the current transfer finishes.');
  const limit = kind === 'files' ? Infinity : kind === 'image/png' ? 16 : 1;
  if (blobs.length > 32) return note('You can send up to 32 files at once.');
  if (blobs.reduce((n, f) => n + f.size, 0) > limit * 1048576)
    return note('The total limit is ' + limit + ' MiB.');
  const session = ws;
  imageSequence++;
  uploading = true;
  const records = kind === 'files' ? beginFiles(blobs.map(b=>b.name),true) : [];
  try {
    const files = [];
    const total = blobs.reduce((n,b) => n + b.size,0);
    const started = performance.now();
    let sent = 0;
    const progress = bytes => {
      const done = sent + bytes;
      records[files.length]?.(Math.floor(bytes*100/Math.max(1,blobs[files.length].size))+'%');
      const speed = done * 1000 / Math.max(1, performance.now()-started);
      $('fileProgress').firstElementChild.textContent =
        (files.length+1) + '/' + blobs.length + ' · ' + Math.floor(100*done/Math.max(1,total)) +
        '% · ' + (speed/1048576).toFixed(1) + ' MiB/s' +
        (speed ? ' · about ' + Math.ceil((total-done)/speed) + ' s left' : '');
      $('fileProgress').hidden = kind !== 'files';
    };
    for (const blob of blobs) {
      progress(0);
      if (signal.aborted || session !== ws) return;
      note('Sending to remote PC · ' + (files.length + 1) + '/' + blobs.length);
      const { upload } = await command('prepare');
      if (signal.aborted) return;
      if (kind === 'files') await uploadFile(session, upload, blob, progress, signal);
      else await exchange(session, upload, blob);
      sent += blob.size;
      records[files.length]?.('waiting to save');
      files.push({ id: upload, name: blob.name, parents: parents[files.length] });
    }
    if (signal.aborted || session !== ws) return;
    const fields = kind === 'files' ? { files, kind } : { id: files[0].id, kind };
    if (kind === 'text/plain' && viewer.rich && blobs[0].type === 'text/html') fields.rich = true;
    if (new TextEncoder().encode(JSON.stringify(fields)).length > 20000) throw Error();
    await command(drop ? 'drop' : 'import', fields);
    records.forEach(set=>set('done'));
    note(drop ? 'Saved to the remote PC\'s Downloads folder.' : 'Paste requested on the remote PC.');
  } catch (error) {
    records.forEach(set=>set(signal.aborted ? 'canceled' : 'failed'));
    if (session === ws && !signal.aborted) note(error?.message === '507' ?
      'The remote PC is out of storage space.' : error?.reason || 'Transfer failed · check the lock state and file names.');
  } finally {
    if (signal.aborted) records.forEach(set=>set('canceled'));
    if (session === ws) uploading = false;
    if (session === ws || !ws) $('fileProgress').hidden = true;
  }
}
$('folder').onclick = async () => {
  try {
    const {signal} = transfers;
    const chosen = saveDirectory ? null : await window.showDirectoryPicker({mode:'readwrite'});
    if (signal.aborted) return;
    saveDirectory = chosen;
    $('folder').textContent = saveDirectory ? 'Clear save folder · ' + saveDirectory.name : 'Choose save folder on this device';
  } catch { note('No save folder was selected.'); }
};
$('read').onclick = () => copySelection('collect');
function pasteText(text) {
  if (!text || !allows('text/plain')) return;
  if (!permitted('upload','text/plain')) return note('The server has restricted sending text.');
  imageSequence++;
  resetPasteSource();
  text = text.replace(/\r\n?/g, '\n');
  const blob = new Blob([text]);
  if (blob.size > 8192 || JSON.stringify(text).length > 20000) sendBlobs([blob], 'text/plain');
  else queueEdit('paste', text);
}
$('paste').onclick = () => {
  pasteText($('plain').value);
  transfer(false);
  focusRemote();
};
const imageTypes = ['image/png', 'image/jpeg', 'image/webp'];
async function pasteClipboard(includeFilesAndText = false) {
  if (!viewer.share) return;
  const {signal} = transfers;
  const session = ws;
  if (!session || !gen || stopping || switching) return;
  try {
    const items = await navigator.clipboard.read();
    if (signal.aborted) return;
    for (const item of items) {
      const type = imageTypes.find((t) => item.types.includes(t));
      if (!type) continue;
      if (!allows('image/png')) return note('Image sending is turned off.');
      const blob = await item.getType(type);
      if (signal.aborted || session !== ws || stopping || switching) return;
      transfer(false);
      focusRemote();
      return sendBlobs([blob], 'image/png');
    }
    if (includeFilesAndText) {
      const files = [];
      if (allows('files')) for (const item of items) {
        for (const type of item.types) {
          const blob = await item.getType(type);
          if (blob instanceof File && blob.name) {
            files.push(blob);
            break;
          }
        }
      }
      if (signal.aborted || session !== ws || stopping || switching) return;
      if (files.length) {
        if (files.length !== items.length) return note('Could not read all the files. Drag them onto the screen.');
        return sendBlobs(files, 'files');
      }
      if (items.some(item => item.types.includes('text/uri-list'))) {
        const item = items.find(item => item.types.includes('text/uri-list'));
        if (/^file:/im.test(await (await item.getType('text/uri-list')).text()))
          return note('Only file names were received. Press ⌘V or drag the files onto the screen.');
      }
      const text = items.find(item => item.types.includes('text/plain'));
      if (text && allows('text/plain')) {
        if (viewer.rich && text.types.includes('text/html')) {
          const html = await text.getType('text/html');
          if (!signal.aborted && session === ws && !switching) return sendBlobs([html],'text/plain');
          return;
        }
        const value = await (await text.getType('text/plain')).text();
        if (!signal.aborted && session === ws && !stopping && !switching) pasteText(value);
        return;
      }
    }
    if (session === ws) note(appleKeyboard
      ? 'Could not get the clipboard content. Press ⌘V or drag files onto the screen.'
      : 'Could not get the clipboard content. Drag files onto the screen.');
  } catch {
    if (!signal.aborted && session === ws && !stopping) {
      note('Allow clipboard read access. On a Mac you can also paste with ⌘V.');
    }
  }
}
$('pasteImage').onclick = () => pasteClipboard();
ime.onpaste = (e) => {
  e.preventDefault();
  if (!viewer.share) return;
  const data = e.clipboardData;
  const files = Array.from(data?.files || []);
  if (!files.length) {
    for (const item of data?.items || []) {
      const file = item.kind === 'file' && item.getAsFile();
      if (file) files.push(file);
    }
  }
  if (files.length) {
    const image = files.length === 1 && imageTypes.includes(files[0].type);
    return sendBlobs(files, image ? 'image/png' : 'files');
  }
  const text = allows('text/plain') && data?.getData('text/plain');
  const html = text && viewer.rich && data?.getData('text/html');
  if (html) return sendBlobs([new Blob([html],{type:'text/html'})],'text/plain');
  if (text) return pasteText(text);
  return pasteClipboard();
};
const waitingDrops = [];
async function enqueueDrop(files, parents = []) {
  if (waitingDrops.length >= 8) return note('The transfer queue is full.');
  const session = ws, signal = transfers.signal;
  const item = document.createElement('li');
  item.textContent = files.length + (files.length === 1 ? ' file' : ' files') + ' waiting ';
  const cancel = document.createElement('button');
  cancel.textContent = 'Remove';
  let removed = false;
  cancel.onclick = () => { removed = true; item.remove(); };
  item.append(cancel);
  $('fileList').prepend(item);
  waitingDrops.push(item);
  try {
    while (!removed && !signal.aborted && (waitingDrops[0] !== item || uploading || downloading))
      await new Promise(resolve=>setTimeout(resolve,150));
    item.remove();
    if (!removed && !signal.aborted && session === ws && allows('files'))
      await sendBlobs(files, 'files', true, parents);
  } finally {
    item.remove();
    waitingDrops.splice(waitingDrops.indexOf(item),1);
  }
}
async function dropTree(entries) {
  const files = [], parents = [], session = ws, signal = transfers.signal;
  let count = 0;
  async function visit(entry, path) {
    if (!entry || signal.aborted || ws !== session || ++count > 256 || path.length > 16 ||
        entry.name.startsWith('.')) throw Error();
    if (entry.isFile) {
      if (files.length >= 32) throw Error();
      files.push(await new Promise((yes,no) => entry.file(yes,no)));
      parents.push(path);
      return;
    }
    const reader = entry.createReader();
    for (;;) {
      const batch = await new Promise((yes,no) => reader.readEntries(yes,no));
      if (!batch.length) return;
      for (const child of batch) await visit(child, [...path,entry.name]);
    }
  }
  try {
    for (const entry of entries) await visit(entry, []);
    if (!files.length) throw Error();
    if (ws === session && !signal.aborted) await enqueueDrop(files,parents);
  } catch {
    if (!signal.aborted) note('Check the folder. Up to 32 files and 16 levels deep, with no hidden items.');
  }
}
for (const type of ['dragover', 'drop']) window.addEventListener(type, (e) => {
  if (!e.dataTransfer.types.includes('Files')) return;
  e.preventDefault();
  if (canvas.hidden || !ws || e.target !== canvas || !allows('files')) { e.dataTransfer.dropEffect = 'none'; return; }
  e.dataTransfer.dropEffect = 'copy';
  if (type === 'drop') {
    const entries = Array.from(e.dataTransfer.items).filter(i => i.kind === 'file').map(i => i.webkitGetAsEntry?.());
    if (entries.some(entry => entry?.isDirectory)) return dropTree(entries);
    enqueueDrop(Array.from(e.dataTransfer.files));
    focusRemote();
  }
});
let printable = null, heldControl = 0;
function attachTextInput(ime) {
ime.addEventListener('beforeinput', (e) => {
  if (composing || e.isComposing || e.inputType !== 'insertText') return;
  if (!printable) return;
  e.preventDefault();
  if (!printable.repeat) {
    if (e.data && /[^ -~]/.test(e.data)) queueEdit('commit', e.data.normalize('NFC'));
    else add('key', printable.code, 1);
  }
  printable = null;
});
ime.addEventListener('compositionstart', () => {
  printable = null;
  composing = true;
  add('release');
});
ime.addEventListener('compositionupdate', (e) => {
  $('preedit').textContent = e.data;
  $('preedit').hidden = !e.data;
});
ime.addEventListener('compositionend', (e) => {
  composing = false;
  $('preedit').hidden = true;
  $('preedit').textContent = '';
  ime.value = '';
  if (e.data) queueEdit('commit', e.data.normalize('NFC'));
});
ime.oninput = () => {
  if (!composing) ime.value = '';
};
ime.onkeydown = ime.onkeyup = (e) => {
  printable = null;
  if (e.code.startsWith('Control')) heldControl = e.type === 'keydown' ? codes[e.code] : 0;
  if (e.isComposing || composing || e.keyCode === 229) return;
  if (macHost && viewer.share && !viewer.remoteCtrl && !e.altKey && !e.shiftKey &&
      (appleKeyboard ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey)) {
    const pressed = e.type === 'keydown' && !e.repeat;
    if (e.code === 'KeyC') {
      e.preventDefault();
      if (pressed) copySelection('selection', !appleKeyboard);
      return;
    }
    if (e.code === 'KeyV') {
      if (!preferRemotePaste) return;
      e.preventDefault();
      if (pressed) {
        const control = !appleKeyboard && heldControl;
        if (control) { add('key', control, 0); add('key', 133, 1); }
        add('key', codes.KeyV, 1);
        add('key', codes.KeyV, 0);
        if (control) { add('key', 133, 0); add('key', control, 1); }
      }
      return;
    }
    if (e.code === 'KeyX' && pressed) preferRemotePaste = true;
  }
  if (macHost && (e.metaKey || e.code.startsWith('Meta'))) {
    const code = codes[e.code];
    if (!code) return;
    e.preventDefault();
    if (e.code.startsWith('Meta')) {
      if (!e.repeat) add('key', code, Number(e.type === 'keydown'));
    } else if (e.type === 'keydown') {
      add('key', code, 1);
      add('key', code, 0);
    }
    return;
  }
  if (e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey &&
      ['KeyA','KeyX','KeyZ','KeyS','KeyF'].includes(e.code)) {
    e.preventDefault();
    if (e.type === 'keydown' && !e.repeat) {
      if (e.code === 'KeyX') preferRemotePaste = true;
      for (const [k, down] of [
        [37, 1],
        [codes[e.code], 1],
        [codes[e.code], 0],
        [37, 0],
      ])
        add('key', k, down);
    }
    return;
  }
  if (e.type === 'keydown' && !e.altKey && !e.shiftKey && e.ctrlKey !== e.metaKey) {
    if (e.code === 'KeyX' && e.ctrlKey) preferRemotePaste = true;
    if (e.code === 'KeyV' && e.metaKey) resetPasteSource();
  }
  const transferShortcut = !macHost && viewer.share && !e.altKey && !e.shiftKey &&
    ((e.metaKey && !e.ctrlKey) || (e.ctrlKey && !e.metaKey && !viewer.remoteCtrl));
  if (transferShortcut && e.code === 'KeyV' && !(preferRemotePaste && e.ctrlKey)) {
    if (appleKeyboard && e.ctrlKey) {
      e.preventDefault();
      if (e.type === 'keydown' && !e.repeat) pasteClipboard(true);
    }
    return;
  }
  if (transferShortcut && e.code === 'KeyC') {
    e.preventDefault();
    if (e.type === 'keydown' && !e.repeat) copySelection();
    return;
  }
  if (e.metaKey || e.code.startsWith('Meta')) return;
  const k = codes[e.code];
  if (!k) return;
  if (
    e.type === 'keydown' &&
    !e.ctrlKey &&
    !e.altKey &&
    e.key.length === 1 &&
    !e.code.startsWith('Numpad')
  ) {
    printable = { code: k, repeat: e.repeat };
    return;
  }
  e.preventDefault();
  if (!e.repeat) add('key', k, Number(e.type === 'keydown'));
};
}
attachTextInput(ime);
canvas.onpointercancel = ime.onblur = window.onblur = () => add('release');
window.addEventListener('pagehide', end);
document.addEventListener('visibilitychange', () => {
  syncVisibility();
});
