(() => {
  const byId = (id) => document.getElementById(id);
  const attr = (el, name, value) => el.setAttribute(name, value);
  function create(parent, tag, attrs) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) attr(el, key, value);
    parent.append(el);
    return el;
  }
  const { sin, cos, PI } = Math;
  const alpha = (el, value) => attr(el, 'opacity', value.toFixed(3));
  const move = (el, x, y, scale = 1) =>
    attr(el, 'transform', `translate(${x.toFixed(2)} ${y.toFixed(2)}) scale(${scale})`);
  const ramp = (value) => {
    const x = Math.max(0, Math.min(1, value));
    return x * x * (3 - 2 * x);
  };
  const random = (n) => Math.random() * n;
  const repeat = (n, fn) => Array.from({ length: n }, (_, i) => fn(i));
  const compact = matchMedia('(max-width: 720px)');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');

  const colors = [];
  function tint(id, ...rows) {
    const group = byId(id);
    const gradient = group.localName.endsWith('Gradient');
    const elements = gradient ? group.children : [group];
    rows.forEach((row, i) => {
      const rgb = row.split(' ').map((hex) => hex.match(/../g).map((v) => parseInt(v, 16)));
      colors.push({ el: elements[i], key: gradient ? 'stop-color' : 'fill', rgb });
    });
  }
  tint(
    'sky',
    '101444 6454d5 367de0 455a84',
    '27317a aa96fa 78c5fb 768faf',
    '615198 ffb6c6 bde9ff 9fb6cf',
    'eb91b2 ffdbb4 fff5d2 d6dce6',
  );
  tint('glow', 'bfe1ff fff7cf fffde6 dce8ff', '799eef ffc7ac fff8be c9d9f4');
  tint('clouds', '797bbe ffe2df ffffff e1e6f1');
  tint('ridge', '494482 c18cde 83b6dc 8fa7c2');
  tint('haze', '24275e 6752cc 457fc1 445e88', '56519c a383ed 88bee1 8da6bf');
  tint('east', '33346e 8261d6 649ad4 6a82a7');
  tint(
    'lake',
    '7689d8 ffcbcd 86def9 94afcc',
    '434397 c697f4 5297dc 637eaa',
    '202861 6954c5 3e6fb5 445981',
  );
  tint('reflection', 'dbecff ffeace fffde0 c9e4fa');
  tint('shore', '24275d 5e48b8 376db3 465e86');
  tint('bank', '191d49 463699 305a96 324a76');
  tint('front', '151941 4739a1 29568b 344d72', '090d2c 19174c 111d42 131c39');
  tint('pinesLeft', '15173d 443598 254d83 31476d');
  tint('pinesRight', '111435 31287d 1b3968 23375b');
  function paint(day, night, rain) {
    const weights = [night, 1 - day - night, day - rain, rain];
    for (const { el, key, rgb } of colors) {
      const channels = rgb[0].map((_, i) =>
        Math.round(rgb.reduce((sum, color, j) => sum + weights[j] * color[i], 0)),
      );
      attr(el, key, 'rgb(' + channels.join(',') + ')');
    }
  }

  const stars = repeat(6, (i) => {
    const group = create(byId('stars'), 'g', {});
    repeat(13, () =>
      create(group, 'circle', { cx: random(440), cy: random(225), r: 0.4 + random(1) }),
    );
    const spark = create(group, 'path', { d: 'M0-6L1-1 6 0 1 1 0 6-1 1-6 0-1-1Z' });
    move(spark, 38 + 62 * i, 36 + random(145), 0.5 + random(0.65));
    return group;
  });
  const clouds = repeat(10, (i) =>
    create(byId('clouds'), 'path', {
      d:
        i % 2
          ? 'M0 0Q17-4 35-4Q49-14 63-10Q83-35 110-12Q129-14 140-5L184 0Q100 4 0 0'
          : 'M0 0L30-4Q51-11 75-7Q97-15 119-5L170 0Q80 3 0 0',
    }),
  );
  const birds = repeat(5, () => create(byId('flock'), 'path', {}));
  const glints = repeat(20, () => create(byId('reflection'), 'ellipse', { ry: 0.85 }));
  const showers = repeat(3, () => {
    const group = create(byId('rain'), 'g', {});
    const tile = repeat(22, () => `M${random(560)} ${random(100)}l-2 8`).join('');
    repeat(6, (i) =>
      create(group, 'path', { d: tile, transform: `translate(${-25 * i} ${100 * i})` }),
    );
    return group;
  });

  function draw(t) {
    const phase = (t % 48) / 48;
    const moon = t >= 48;
    const height = sin(phase * PI);
    const day = moon ? 0 : ramp((height - 0.32) / 0.55);
    const night = moon ? ramp(height / 0.54) : 0;
    const rain = day * ramp((t - 12) / 5) * ramp((26 - t) / 6);
    const x = 210 - (compact.matches ? 98 : 118) * cos(phase * PI);
    const y = 299 - (compact.matches ? 106 : 213) * height;
    paint(day, night, rain);
    move(byId('orbit'), x, y);
    alpha(byId('orbit'), ramp(height / 0.2) * (1 - 0.95 * rain));
    alpha(byId('sun'), moon ? 0 : 1);
    alpha(byId('moon'), moon ? 1 : 0);
    move(byId('stars'), -18 * sin((t * PI) / 48), 0);
    alpha(byId('stars'), 0.58 + 0.42 * night - 0.58 * day);
    stars.forEach((el, i) => alpha(el, 0.68 + 0.32 * sin(1.8 * t + i * 4)));

    clouds.forEach((el, i) => {
      const speed = i % 3 === 0 ? 15 : 7.5;
      move(el, ((t * speed + i * 251) % 720) - 290, 48 + ((i * 57) % 151), 0.6 + (i % 5) * 0.23);
      alpha(el, (0.23 + 0.23 * day - 0.12 * night + 0.22 * rain) * (i < 5 ? 1 : rain));
    });
    const flight = (t + 3.5) % 19.2;
    alpha(byId('flock'), (1 - night) * (1 - rain));
    birds.forEach((el, i) => {
      const flap = 5 * sin(10 * t + i * 1.7) * ramp(0.7 + sin(2 * t + i)) - 2;
      attr(el, 'd', `M-10 ${flap}Q-4 -4 0 1Q4 -4 10 ${flap}`);
      move(
        el,
        flight * 32 - 40 - 23 * i,
        (compact.matches ? 207 : 133) +
          21 * sin(flight * 0.29 + i * 0.15) +
          (i % 2 ? -1 : 1) * i * 7,
        1 - i * 0.09,
      );
    });
    alpha(byId('reflection'), (0.3 + height * 0.65) * (1 - 0.78 * rain));
    glints.forEach((el, i) => {
      const wave = t * 2.6 + 2.4 * i;
      attr(el, 'rx', (26 - i) * (1 + 0.48 * sin(wave)));
      move(
        el,
        210 + (x - 210) * 0.62 + (9 + i) * cos(i * 13) + 4 * sin(wave),
        302 + 3 * i + 0.7 * cos(wave),
      );
    });
    alpha(byId('rain'), rain * 0.48);
    if (rain)
      showers.forEach((el, i) => {
        const offset = ((t * (220 + i * 70)) % 100) - 100;
        move(el, -offset / 4, offset);
      });
  }

  const button = byId('sceneMotion');
  const welcome = byId('welcome');
  let paused = reduced.matches;
  let elapsed = 40;
  let frame, last;
  function tick(now) {
    if (now - last >= 1000 / 30) {
      elapsed = (elapsed + Math.min(now - last, 100) / 1000) % 96;
      last = now;
      draw(elapsed);
    }
    frame = requestAnimationFrame(tick);
  }
  function sync() {
    cancelAnimationFrame(frame);
    if (document.hidden || welcome.hidden) return;
    draw(elapsed);
    if (paused) return;
    last = performance.now();
    frame = requestAnimationFrame(tick);
  }
  function setPaused(value) {
    paused = value;
    button.title = paused ? 'Play scenery' : 'Pause scenery';
    attr(button, 'aria-label', button.title);
    attr(button.querySelector('path'), 'd', paused ? 'M5 3l8 5-8 5Z' : 'M4 3h3v10H4zm5 0h3v10H9z');
    sync();
  }
  button.onclick = () => setPaused(!paused);
  reduced.addEventListener('change', () => setPaused(reduced.matches));
  compact.addEventListener('change', sync);
  document.addEventListener('visibilitychange', sync);
  new MutationObserver(sync).observe(welcome, { attributes: true, attributeFilter: ['hidden'] });
  setPaused(paused);
  button.hidden = false;
})();
