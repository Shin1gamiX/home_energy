// Pure presentation logic. Routing is estimated, not independently metered.
window.energyFlowState = (values, mode, chargingRouting) => {
  const positive = value => Number.isFinite(value) && value >= 0.5;
  const valid = key => Number.isFinite(values[key]);
  const charging = positive(values.battery);
  const discharging = valid('battery') && values.battery <= -0.5;
  const waiting = valid('battery') && !charging && !discharging && mode === 'Mains' && valid('soc') && values.soc < 40;
  const batteryState = charging ? 'charging' : discharging ? 'discharging' : waiting ? 'waiting' : 'idle';
  // An older snapshot with zero total import also has zero on both grid branches.
  // Positive total import alone cannot identify either destination.
  const gridBranch = key => valid(key) && values[key] >= 0 ? values[key]
    : !(key in values) && values.grid === 0 ? 0 : null;
  const houseImport = gridBranch('grid_house');
  // Status-aware packets already carry the collector's estimates. Unknown status
  // cannot support a positive charging path. A measured zero remains usable.
  const confirmedCharge = (watts, active) => {
    if (chargingRouting === undefined || watts === null || watts === 0 || active === true) return watts;
    return active === false ? 0 : null;
  };
  const chargingImport = confirmedCharge(gridBranch('grid_battery'), chargingRouting?.mains_active);
  const bridgeRouting = chargingRouting !== undefined || Object.hasOwn(values, 'bridge');
  const load = valid('load') ? Math.max(0, values.load) : 0;
  const pv = valid('pv') ? Math.max(0, values.pv) : 0;
  const gridHouse = Math.min(houseImport ?? 0, load);
  const routeValue = key => valid(key) ? Math.max(0, values[key]) : 0;
  const batteryHouse = bridgeRouting ? routeValue('battery_house')
    : discharging ? Math.min(-values.battery, load - gridHouse) : 0;
  const gridBattery = charging ? Math.min(chargingImport ?? 0, values.battery) : 0;
  // Even without flags, zero import or a non-importing bridge independently rules
  // out AC charging. Preserve the collector's positively attributed PV watts.
  const solarSupported = chargingRouting?.solar_active ?? (charging && values.grid_battery === 0);
  const solarBattery = bridgeRouting ? confirmedCharge(routeValue('solar_battery'), solarSupported) ?? 0
    : charging && chargingImport !== null ? Math.min(pv, values.battery - gridBattery) : 0;
  const houseSourcesKnown = houseImport !== null && valid('load') && (bridgeRouting
    ? valid('battery_house') && valid('solar_house') : valid('pv') && valid('battery'));
  const solarHouse = bridgeRouting ? routeValue('solar_house')
    : houseSourcesKnown ? Math.min(pv - solarBattery, load - gridHouse - batteryHouse) : 0;
  const routeWatts = { gridHouse, gridBattery, solarHouse, batteryHouse, solarBattery };
  return { batteryState, batteryLabel: !valid('battery') ? 'No report' : charging ? 'Charging' : discharging ? 'Discharging' : waiting ? 'Waiting to charge' : 'Standby',
    houseSourcesKnown, routeWatts, gridBatteryEstimate: chargingImport,
    routes: Object.fromEntries(Object.entries(routeWatts).map(([key, watts]) => [key, positive(watts)])) };
};

window.energyModeLabel = mode => mode === 'Mains' ? 'Grid' : mode || '—';
window.energySupplyLabel = (values, state = window.energyFlowState(values)) => {
  if (!state.houseSourcesKnown) return 'Unknown supply';
  if (values.load <= 0) return 'Standby';
  const flows = state.routeWatts;
  const sources = { Grid: flows.gridHouse, Solar: flows.solarHouse, Battery: flows.batteryHouse };
  const active = Object.keys(sources).filter(key => sources[key] > Math.max(20, values.load * .02));
  if (active.length > 1) return 'Mixed';
  if (active.length) return active[0];
  const largest = Object.keys(sources).sort((a, b) => sources[b] - sources[a])[0];
  return sources[largest] > 0 ? largest : 'Unknown supply';
};

// Self-contained SVG presentation engine: no extra public route or dependency.
window.energyComets = (() => {
  const clamp = (value, low, high) => Math.max(low, Math.min(high, value));
  const wrap = (value, length) => ((value % length) + length) % length;
  const mix = (a, b, t) => ({ x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t });

  function roundedOutline({ x, y, width, height, radius }) {
    const r = clamp(radius, 0, Math.min(width, height) / 2);
    const segments = [];
    const line = (a, b) => segments.push({ length: Math.hypot(b.x - a.x, b.y - a.y), point: t => mix(a, b, t) });
    const arc = (cx, cy, angle) => segments.push({ length: Math.PI * r / 2,
      point: t => ({ x: cx + r * Math.cos(angle + t * Math.PI / 2), y: cy + r * Math.sin(angle + t * Math.PI / 2) }) });
    line({ x: x + r, y }, { x: x + width - r, y });
    arc(x + width - r, y + r, -Math.PI / 2);
    line({ x: x + width, y: y + r }, { x: x + width, y: y + height - r });
    arc(x + width - r, y + height - r, 0);
    line({ x: x + width - r, y: y + height }, { x: x + r, y: y + height });
    arc(x + r, y + height - r, Math.PI / 2);
    line({ x, y: y + height - r }, { x, y: y + r });
    arc(x + r, y + r, Math.PI);
    const length = segments.reduce((sum, segment) => sum + segment.length, 0);
    function point(distance) {
      let rest = wrap(distance, length);
      for (const segment of segments) {
        if (rest <= segment.length) return segment.point(segment.length ? rest / segment.length : 0);
        rest -= segment.length;
      }
      return segments[0].point(0);
    }
    function port(side, fraction = .5) {
      const horizontal = width - 2 * r, vertical = height - 2 * r, corner = Math.PI * r / 2;
      const px = clamp(width * fraction - r, 0, horizontal);
      const py = clamp(height * fraction - r, 0, vertical);
      const distance = { top: px, right: horizontal + corner + py,
        bottom: horizontal + 2 * corner + vertical + horizontal - px,
        left: 2 * horizontal + 3 * corner + vertical + vertical - py }[side];
      if (!Number.isFinite(distance)) throw new Error('Unknown connection side');
      return { ...point(distance), distance };
    }
    return { length, point, port };
  }

  function borderBranches(outline, port, isSource) {
    const half = outline.length / 2;
    const start = isSource ? port.distance + half : port.distance;
    return [1, -1].map(direction => ({ length: half,
      point: distance => outline.point(start + direction * clamp(distance, 0, half)) }));
  }

  // Arc-length sampling keeps the head speed even through curves and rounded corners.
  function sampleCurve(pointAt, count = 160) {
    const points = Array.from({ length: count + 1 }, (_, i) => pointAt(i / count));
    const distances = [0];
    for (let i = 1; i < points.length; i++) distances.push(distances[i - 1] + Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y));
    const length = distances.at(-1);
    function point(distance) {
      const target = clamp(distance, 0, length);
      let lo = 1, hi = distances.length - 1;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (distances[mid] < target) lo = mid + 1; else hi = mid; }
      const span = distances[lo] - distances[lo - 1];
      return mix(points[lo - 1], points[lo], span ? (target - distances[lo - 1]) / span : 0);
    }
    return { length, point };
  }

  function cubic(a, b, c, d) {
    return sampleCurve(t => {
      const u = 1 - t;
      return { x: u ** 3 * a.x + 3 * u ** 2 * t * b.x + 3 * u * t ** 2 * c.x + t ** 3 * d.x,
        y: u ** 3 * a.y + 3 * u ** 2 * t * b.y + 3 * u * t ** 2 * c.y + t ** 3 * d.y };
    });
  }

  function pathData(curve, from = 0, to = curve.length, count = 80) {
    return Array.from({ length: count + 1 }, (_, index) => {
      const p = curve.point(from + (to - from) * index / count);
      return `${index ? 'L' : 'M'}${p.x.toFixed(2)} ${p.y.toFixed(2)}`;
    }).join(' ');
  }

  function timings(linkLength) {
    // Power changes launch frequency, not an individual comet's speed.
    // Cross long connections quickly while keeping short transfers visible.
    const gather = .8;
    const travel = clamp(linkLength / 450, .4, 1.2);
    const spread = gather;
    const fade = .35, rest = .45;
    return { gather, travel, spread, fade, rest, total: gather + travel + spread + fade + rest };
  }

  function cadence(watts, timing) {
    const beams = !Number.isFinite(watts) || watts <= 0 ? 0 : watts < 300 ? 1 : watts <= 1000 ? 2 : 3;
    return { beams, tier: ['off', 'slow', 'medium', 'fast'][beams], interval: beams ? timing.total / beams : 0 };
  }

  function beamStateAt(time, timing, index, beams) {
    if (!Number.isInteger(beams) || beams < 1 || beams > 3 || index < 0 || index >= beams) {
      return { phase: 'waiting', progress: 0 };
    }
    // Each reusable slot starts one interval later and repeats only after its
    // complete cycle. This bounds concurrency without accumulating particles.
    const elapsed = time - index * timing.total / beams;
    return elapsed < 0 ? { phase: 'waiting', progress: 0 }
      : { ...phaseAt(elapsed, timing), cycle: Math.floor(elapsed / timing.total) };
  }

  // One uninterrupted border pass per lane. Overlapping requests join that pass;
  // they are not queued or replayed after it, which avoids a permanently busy rim.
  class BorderPassCoalescer {
    constructor() { this.reset(); }
    reset() { this.owners = new Map(); this.seen = new Set(); }
    select(requests) {
      const current = new Map(requests.map(request => [request.id, request]));
      for (const [box, id] of this.owners) if (!current.has(id)) this.owners.delete(box);
      for (const request of requests) {
        if (!this.seen.has(request.id) && !this.owners.has(request.box)) this.owners.set(request.box, request.id);
      }
      this.seen = new Set(current.keys());
      return new Map([...this.owners].map(([box,id]) => [box,current.get(id)]));
    }
  }

  function phaseAt(time, timing) {
    let local = wrap(time, timing.total);
    for (const phase of ['gather', 'travel', 'spread', 'fade', 'rest']) {
      if (local < timing[phase]) return { phase, progress: local / timing[phase] };
      local -= timing[phase];
    }
    return { phase: 'rest', progress: 0 };
  }

  function create(scene) {
    const element = (tag, attributes = {}) => {
      const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
      return node;
    };
    const media = matchMedia('(prefers-reduced-motion: reduce)');
    let sceneVisible = typeof IntersectionObserver === 'undefined';
    const svg = element('svg', { class: 'energy-connections comet-layer', 'aria-hidden': 'true' });
    const definitions = element('defs');
    const glow = element('filter', { id: 'comet-soft-glow', x: '-50%', y: '-50%', width: '200%', height: '200%' });
    glow.append(element('feGaussianBlur', { stdDeviation: '1.6' }));
    definitions.append(glow); svg.append(definitions); scene.append(svg);
    const routes = {
      gridHouse: { from: 'grid', to: 'load', color: '#8861ba' },
      gridBattery: { from: 'grid', to: 'battery', color: '#8861ba' },
      batteryHouse: { from: 'battery', to: 'load', color: '#169779' },
      solarBattery: { from: 'solar', to: 'battery', color: '#bc8116' },
      solarHouse: { from: 'solar', to: 'load', color: '#bc8116' },
    };
    const cards = Object.fromEntries(['grid', 'solar', 'battery', 'load'].map(name => [name, scene.querySelector(`.${name}-label`)]));
    const borderEffects = new Map(), borderPasses = new BorderPassCoalescer();
    let active = [], wattsByRoute = {}, enabled = false, disposed = false;
    let seconds = 0, previous = null, frame = null, layoutFrame = null, layoutSignature = '';

    class Comet {
      constructor(parent, color, small = false) {
        this.small = small;
        this.intensity = small ? .45 : 1;
        this.group = element('g', { class: `comet-particle ${small ? 'comet-border' : 'comet-transfer'}` });
        this.halo = element('path', { class:'comet-trail', stroke:color, 'stroke-width':small ? 4 : 9, opacity:small ? '.12' : '.3', filter:'url(#comet-soft-glow)' });
        this.parts = Array.from({length:18}, (_, i) => element('path', { class:'comet-trail', stroke:color,
          'stroke-width':(.35 + (small ? 1.3 : 2.8) * (i + 1) / 18).toFixed(2), opacity:(.08 + .88 * (i + 1) / 18).toFixed(2) }));
        this.head = element('circle', { r:small ? 1.3 : 3, fill:small ? color : '#f5fffb', stroke:color, 'stroke-width':small ? '.8' : '1.5' });
        this.color = color;
        this.group.append(this.halo, ...this.parts, this.head); parent.append(this.group);
      }
      hide() { this.group.style.display = 'none'; }
      setColor(color) {
        if (this.color === color) return;
        this.color = color;
        [this.halo,...this.parts,this.head].forEach(node=>node.setAttribute('stroke',color));
        if (this.small) this.head.setAttribute('fill',color);
      }
      draw(curve, progress, tail = 46, opacity = 1) {
        this.group.style.display = ''; this.group.style.opacity = opacity * this.intensity;
        const end = Math.min(curve.length, Math.max(0, progress) * curve.length);
        const start = Math.max(0, end - Math.min(tail, curve.length * .75));
        this.halo.setAttribute('d', pathData(curve, start, end, 20));
        this.parts.forEach((part, i) => part.setAttribute('d', pathData(curve, start + (end-start) * i/18, start + (end-start) * (i+1)/18, 3)));
        const p = curve.point(end); this.head.setAttribute('cx', p.x); this.head.setAttribute('cy', p.y);
      }
    }


    function card(name, bounds) {
      const node = cards[name], box = node.getBoundingClientRect();
      const inset = 2.3;
      return { x:box.left-bounds.left-inset, y:box.top-bounds.top-inset,
        width:box.width+2*inset, height:box.height+2*inset,
        radius:parseFloat(getComputedStyle(node).borderTopLeftRadius)+inset };
    }

    // Rounded bends laid out by distance so the moving light stays on the track.
    function elbowLink(a, b, y) {
      const direction = Math.sign(b.x - a.x);
      const dx = Math.abs(b.x - a.x);
      const r = Math.max(0, Math.min(20, dx / 2, y - a.y, b.y - y));
      if (r < 1) return cubic(a, { x: a.x, y }, { x: b.x, y }, b);
      const first = y - r - a.y, arc = Math.PI * r / 2, across = dx - 2 * r;
      const length = first + 2 * arc + across + b.y - y - r;
      function point(d) {
        if (d <= first) return { x: a.x, y: a.y + d };
        d -= first;
        if (d < arc) return { x: a.x + direction * r * (1 - Math.cos(d / r)), y: y - r + r * Math.sin(d / r) };
        d -= arc;
        if (d <= across) return { x: a.x + direction * (r + d), y };
        d -= across;
        if (d < arc) return { x: b.x - direction * r * (1 - Math.sin(d / r)), y: y + r * (1 - Math.cos(d / r)) };
        return { x: b.x, y: y + r + d - arc };
      }
      return { length, point };
    }

    function sceneGeometry(bounds) {
      const boxes = Object.fromEntries(Object.keys(cards).map(name => [name, card(name, bounds)]));
      const { grid, solar, load, battery } = boxes;
      const gap = solar.x - grid.x - grid.width;
      // A central gap narrower than the house plus two side rails needs stacked routes.
      const compact = gap < 305;
      const ceiling = Math.max(solar.y + solar.height, grid.y + grid.height);
      const floor = Math.min(battery.y, load.y);
      // The picture has a transparent margin above its roof. Keep the roof below
      // both charging paths on compact screens, even if only one is active.
      const size = compact
        ? Math.min(bounds.width * .64, Math.max(130, (floor - ceiling - 43) * 2.12), 320)
        : Math.min(540, gap - 40);
      const top = compact ? ceiling + 54 - size * .203 : bounds.height * .52 - size * .5;
      return { boxes, compact, ceiling, floor, size, top };
    }

    function routeGeometry(key, geometry) {
      const route = routes[key];
      const { boxes, compact, ceiling, floor } = geometry;
      const fromBox = boxes[route.from], toBox = boxes[route.to];
      const from = roundedOutline(fromBox), to = roundedOutline(toBox);
      const left = route.from === 'grid';
      let a, b, link;
      if (key === 'batteryHouse') {
        const top = Math.max(fromBox.y, toBox.y);
        const bottom = Math.min(fromBox.y + fromBox.height, toBox.y + toBox.height);
        const sharedY = top + (bottom - top) * (compact ? .5 : .78);
        a = from.port('left', (sharedY - fromBox.y) / fromBox.height);
        b = to.port('right', (sharedY - toBox.y) / toBox.height);
      } else if (key === 'gridHouse' || key === 'solarBattery') {
        a = from.port('bottom', left ? .15 : .85);
        b = to.port('top', left ? .15 : .85);
      } else if (compact) {
        a = from.port('bottom', left ? .58 : .42);
        b = to.port('top', left ? .66 : .34);
        const lane = !left && wattsByRoute.gridBattery >= .5 ? 2 : 1;
        link = elbowLink(a, b, ceiling + Math.min(20, (floor - ceiling) / 3) * lane);
      } else {
        // On wide screens rotate the same pair of bends to follow the side of the picture.
        a = from.port(left ? 'right' : 'left', left ? .36 : .48);
        b = to.port(left ? 'left' : 'right', .32);
        const side = left ? Math.min(boxes.solar.x, b.x) - 25 : Math.max(boxes.grid.x + boxes.grid.width, b.x) + 25;
        const sign = left ? 1 : -1;
        const swap = p => ({ x: p.y, y: sign * p.x });
        const path = elbowLink(swap(a), swap(b), sign * side);
        link = {
          length: path.length,
          // Place the arrow on the vertical leg before the last bend.
          arrowInset: 52,
          point(d) {
            const p = path.point(d);
            return { x: sign * p.y, y: p.x };
          },
        };
      }
      if (!link) {
        const length = Math.hypot(b.x - a.x, b.y - a.y);
        link = { length, point: d => mix(a, b, length ? d / length : 0) };
      }
      return { from, to, a, b, link };
    }

    function addMarkers(group, a, b, link) {
      // The short Battery → House connection has room for a single arrow.
      const short = link.length < 24;
      if (short) {
        group.setAttribute('data-short', 'true');
      } else {
        for (const p of [a, b]) group.append(element('circle', { class:'comet-port', cx:p.x, cy:p.y, r:'3.2' }));
      }
      const distance = short ? link.length : link.length - Math.min(link.arrowInset ?? 19, link.length / 2);
      const tip = link.point(distance), before = link.point(Math.max(0, distance - 1));
      const angle = Math.atan2(tip.y - before.y, tip.x - before.x) * 180 / Math.PI;
      group.append(element('path', {
        class: 'flow-chevron', d: short ? 'M-4 -4 L0 0 L-4 4' : 'M-4 -5 L1 0 L-4 5',
        transform: `translate(${tip.x} ${tip.y}) rotate(${angle})`,
      }));
    }

    function buildRoute(key, watts, index, geometry) {
      const route = { ...routes[key], color: routeColor(key) };
      const { from, to, a, b, link } = routeGeometry(key, geometry);

      const group = element('g', { 'data-comet-route':key, 'data-watts':watts });
      group.style.setProperty('--comet-color', route.color);
      const d = pathData(link, 0, link.length, Math.max(80, Math.ceil(link.length / 3)));
      const track = element('path', { class:'comet-track', stroke:route.color, d });
      // A quiet surface-coloured underlay keeps routes readable over the artwork.
      const underlay = element('path', { class:'comet-track-underlay', fill:'none', stroke:'none', d });
      group.append(underlay, track);
      addMarkers(group, a, b, link);
      const source = borderBranches(from,a,true), target = borderBranches(to,b,false);
      const timing = timings(link.length), schedule = cadence(watts, timing);
      const beams = Array.from({length:schedule.beams}, (_, index) => {
        const node = element('g', { 'data-beam':index });
        group.append(node);
        return { node, comet:new Comet(node,route.color) };
      });
      svg.append(group);
      group.dataset.cycle = timing.total.toFixed(3);
      group.dataset.tier = schedule.tier;
      group.dataset.beamLimit = schedule.beams;
      group.dataset.launchInterval = schedule.interval.toFixed(3);
      group.dataset.linkLength = link.length.toFixed(2);
      group.dataset.gatherSeconds = timing.gather;
      group.dataset.travelSeconds = timing.travel.toFixed(3);
      group.dataset.spreadSeconds = timing.spread;
      // Each charging source keeps its own arrival colour on the battery.
      const targetLane = route.to === 'battery' ? key : route.to;
      return { key, from:route.from, to:route.to, targetLane, color:route.color, group, track, link, source, target, beams, timing, schedule, delay:index*.7 };
    }

    function routeColor(key) {
      const token = { grid: '--theme-grid', battery: '--theme-house', solar: '--theme-solar' }[routes[key].from];
      return getComputedStyle(scene).getPropertyValue?.(token).trim() || routes[key].color;
    }
    function themeChanged() {
      for (const route of active) {
        route.color = routeColor(route.key);
        route.group.style.setProperty('--comet-color', route.color);
        route.track.setAttribute('stroke', route.color);
        route.beams.forEach(beam => beam.comet.setColor(route.color));
      }
      // Recolour the current frame; a theme switch must not restart the cycle.
      draw();
    }

    function clearParticles() {
      for (const route of active) {
        for (const beam of route.beams) { beam.comet.hide(); beam.node.dataset.phase = 'stopped'; }
        route.group.dataset.activeBeams = '0';
      }
      for (const effect of borderEffects.values()) {
        effect.movers.forEach(mover => mover.hide());
        effect.node.dataset.active = 'false';
      }
      borderPasses.reset();
    }

    function draw() {
      if (!enabled || media.matches) { clearParticles(); return; }
      const requests = [];
      for (const route of active) {
        const phases = [];
        route.beams.forEach(({ comet, node }, index) => {
          comet.hide();
          const state = beamStateAt(seconds - route.delay, route.timing, index, route.schedule.beams);
          node.dataset.phase = state.phase;
          phases.push(state.phase);
          const event = `${route.key}:${index}:${state.cycle}`;
          if (state.phase === 'gather') requests.push({
            id: `${event}:source`, box: route.from, color: route.color,
            paths: route.source, phase: 'gather', progress: state.progress, opacity: Math.min(1, state.progress * 8),
          });
          if (state.phase === 'travel') comet.draw(route.link, state.progress, 60);
          if (state.phase === 'spread' || state.phase === 'fade') requests.push({
            id: `${event}:target`, box: route.targetLane, color: route.color, paths: route.target, phase: state.phase,
            progress: state.phase === 'fade' ? 1 : state.progress, opacity: state.phase === 'fade' ? 1 - state.progress : 1,
          });
        });
        route.group.dataset.phase = phases.join(',');
        route.group.dataset.activeBeams = phases.filter(phase => ['gather', 'travel', 'spread', 'fade'].includes(phase)).length;
      }
      const selected = borderPasses.select(requests);
      for (const [box, effect] of borderEffects) {
        effect.movers.forEach(mover => mover.hide());
        const request = selected.get(box);
        effect.node.dataset.active = String(Boolean(request));
        effect.node.dataset.phase = request?.phase || 'idle';
        if (!request) continue;
        effect.movers.forEach((mover, index) => {
          mover.setColor(request.color);
          mover.draw(request.paths[index], request.progress, 30, request.opacity);
        });
      }
    }

    function cancelFrame() {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = null; previous = null;
    }
    function requestFrame() {
      const running = enabled && !media.matches && !document.hidden && sceneVisible && active.length > 0 && !disposed;
      svg.dataset.motion = !enabled ? 'stopped' : media.matches ? 'reduced' : document.hidden ? 'hidden' : !sceneVisible ? 'offscreen' : running ? 'running' : 'idle';
      if (running && frame === null) frame = requestAnimationFrame(tick);
    }
    function tick(timestamp) {
      frame = null;
      if (previous !== null) seconds += Math.min(.1, Math.max(0, (timestamp - previous) / 1000));
      previous = timestamp;
      draw(); requestFrame();
    }
    function updateMotion() {
      cancelFrame();
      clearParticles();
      // Resume from a clean gather, never halfway through a stale transfer.
      seconds = 0;
      svg.style.display = enabled ? '' : 'none';
      draw(); requestFrame();
    }

    function layout() {
      layoutFrame = null;
      if (disposed) return;
      const bounds = scene.getBoundingClientRect();
      if (!bounds.width || !bounds.height) return;
      const keys = Object.keys(routes).filter(key => wattsByRoute[key] >= .5);
      const geometry = sceneGeometry(bounds);
      const signature = JSON.stringify([bounds.width, bounds.height,
        geometry.boxes,
        keys.map(key => [key, cadence(wattsByRoute[key], timings(0)).beams])]);
      // Polling/translation updates must not restart a cycle unless geometry or
      // routing actually changed. Watt changes within a tier only update metadata.
      if (signature === layoutSignature) {
        active.forEach(route => { route.group.dataset.watts = wattsByRoute[route.key]; });
        return;
      }
      layoutSignature = signature;
      scene.style.setProperty('--diagram-size', geometry.size + 'px');
      scene.style.setProperty('--diagram-top', geometry.top + 'px');
      cancelFrame(); clearParticles();
      active.forEach(route => route.group.remove());
      borderEffects.forEach(effect => effect.node.remove()); borderEffects.clear();
      svg.setAttribute('viewBox', `0 0 ${bounds.width} ${bounds.height}`);
      active = keys.map((key, index) => buildRoute(key, wattsByRoute[key], index, geometry));
      const lanes = new Map(active.flatMap(route => [[route.from, route.from], [route.targetLane, route.to]]));
      for (const [lane, box] of lanes) {
        const node = element('g', { 'data-border-box': box, 'data-border-lane': lane, 'data-active': 'false' });
        svg.append(node);
        borderEffects.set(lane, { node, movers: [new Comet(node, '#169779', true), new Comet(node, '#169779', true)] });
      }
      seconds = 0;
      draw(); requestFrame();
    }
    function scheduleLayout() {
      if (!disposed && layoutFrame === null) layoutFrame = requestAnimationFrame(layout);
    }
    function visibilityChanged() {
      cancelFrame();
      requestFrame();
    }
    const observer = new ResizeObserver(scheduleLayout);
    const visibilityObserver = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
      if (disposed) return;
      const entry = entries.find(item => item.target === scene);
      if (!entry || sceneVisible === entry.isIntersecting) return;
      sceneVisible = entry.isIntersecting;
      visibilityChanged();
    });
    visibilityObserver?.observe(scene);
    // A seasonal class can move the cards without resizing them.
    const placement = !document.body || typeof MutationObserver === 'undefined' ? null : new MutationObserver(scheduleLayout);
    placement?.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    observer.observe(scene);
    Object.values(cards).forEach(node => observer.observe(node));
    media.addEventListener('change', updateMotion);
    document.addEventListener('visibilitychange', visibilityChanged);
    window.addEventListener('themechange', themeChanged);
    updateMotion();

    return {
      setState(state) {
        wattsByRoute = Object.fromEntries(Object.keys(routes).map(key => [
          key, state.routes[key] && Number.isFinite(state.routeWatts[key]) ? Math.max(0, state.routeWatts[key]) : 0,
        ]));
        scheduleLayout();
      },
      setEnabled(value) {
        const next = Boolean(value);
        if (next === enabled || disposed) return;
        enabled = next;
        updateMotion();
      },
      destroy() {
        disposed = true;
        cancelFrame();
        if (layoutFrame !== null) cancelAnimationFrame(layoutFrame);
        observer.disconnect();
        placement?.disconnect();
        scene.style.removeProperty('--diagram-size');
        scene.style.removeProperty('--diagram-top');
        visibilityObserver?.disconnect();
        media.removeEventListener('change', updateMotion);
        document.removeEventListener('visibilitychange', visibilityChanged);
        window.removeEventListener('themechange', themeChanged);
        svg.remove();
      },
    };
  }
  return { roundedOutline, borderBranches, cubic, pathData, timings, cadence, beamStateAt, phaseAt, BorderPassCoalescer, create };
})();

// Shared localization is also used by the history page.
window.energyI18n = (() => {
  const translations = {
    ru: {
      'Design preview · simulated history, not live inverter data.': 'Предпросмотр · искусственная история, не данные вашего инвертора.',
      'Refresh available in {time}': 'Обновление через {time}',
      'Retry in {time}': 'Повтор через {time}',
      'Try again': 'Повторить',
      'Snapshot loaded {time} · manual refresh': 'Данные загружены в {time} · обновление вручную',
      'Report window': 'Период отчёта', 'Selected period summary': 'Итоги выбранного периода',
      'Showing the report interval. Date controls return to normal browsing.': 'Показан период отчёта. Выбор даты возвращает обычный просмотр.',
      'Overview': 'Обзор', 'History': 'История', 'Main navigation': 'Основная навигация',
      'Management': 'Управление', 'Management · Home Energy': 'Управление · Home Energy',
      'Live · updated {seconds}s ago': 'Онлайн · обновлено {seconds} с назад',
      'Displayed statistics': 'Отображаемые показатели', 'Legacy readings': 'Старые показатели',
      'Energy summaries. Scroll to see more.': 'Сводки энергии. Прокрутите для просмотра остальных.',
      'Battery: + charging · − discharging': 'Батарея: + заряд · − разряд',
      'Fit recorded time': 'По времени записей', 'Rapid changes': 'Частые смены', '{n} changes': '{n} смен',
      'Electrical details': 'Электрические параметры', 'PV channels, voltage and current': 'Каналы PV, напряжение и ток',
      '{n} selected': 'Выбрано: {n}',
      'Rapid changes are grouped. Select a block to zoom into individual intervals.': 'Частые смены сгруппированы. Выберите блок, чтобы увидеть отдельные интервалы.',
      'Select an interval for exact times. Drag across the timeline to zoom.': 'Выберите интервал для точного времени. Выделите участок шкалы для увеличения.',
      'Inverter · ': 'Инвертор · ', 'Off-Grid': 'Автономный',
      'House supply · {source}': 'Питание дома · {source}',
      'Not refreshed yet': 'Ещё не обновлено',
      'Snapshot loaded {time} · refresh to update': 'Данные загружены в {time} · обновите для новых показаний',
      'House supply': 'Питание дома', 'Zoom in': 'Приблизить', 'Upcoming': 'Впереди',
      'Start': 'Начало', 'End': 'Конец', 'Previous interval': 'Предыдущий интервал', 'Next interval': 'Следующий интервал',
      'Select an interval to see its times.': 'Выберите интервал, чтобы увидеть время.',
      '{n} changes · select to zoom': 'Переходов: {n} · нажмите для увеличения',
      'Striped blocks contain multiple changes. Select to zoom, or drag across the timeline.': 'Полосатые блоки содержат несколько переходов. Нажмите для увеличения или выделите участок шкалы.',
      'Today': 'Сегодня',
      'Previous month': 'Предыдущий месяц', 'Next month': 'Следующий месяц', 'Close calendar': 'Закрыть календарь',
      'Recorded data available': 'Есть записанные данные', 'No recorded data': 'Нет записанных данных', 'Future date': 'Будущая дата',
      'Loading recorded dates…': 'Загрузка дат с записями…', 'Recorded dates unavailable': 'Даты с записями недоступны',
      'A highlight means some readings exist, not a complete day.': 'Выделение означает наличие показаний, но не обязательно за весь день.',
      'Use arrow keys for days, Page Up or Page Down for months, and Escape to close.': 'Стрелки — выбор дня, Page Up и Page Down — выбор месяца, Escape — закрыть.',
      'All time': 'Всё время', 'Total recorded': 'Всего за время записи',
      'All available recorded history': 'Вся сохранённая история',
      'Monthly breakdown': 'По месяцам', 'Grand total': 'Общий итог',
      'Recorded energy · kWh': 'Записанная энергия · кВт·ч',
      'Month in progress': 'Текущий месяц', 'No recorded energy yet.': 'Данных об энергии пока нет.',
      '{percent} recorded · {duration}': 'Записано {percent} · {duration}',
      '{days} d - {hours} h': '{days} д - {hours} ч', '{hours} h': '{hours} ч',
      '{percent} recorded': 'Записано {percent}',
      'Select a month to open its graphs. All values in kWh.': 'Выберите месяц, чтобы открыть графики. Все значения в кВт·ч.',
      'Monthly energy totals. Scroll to see all columns.': 'Итоги энергии по месяцам. Прокрутите, чтобы увидеть все столбцы.',
      'Monthly energy totals in kWh': 'Итоги энергии по месяцам в кВт·ч',
      'Open {month} history': 'Открыть историю: {month}',
      'Totals since recording began, not inverter lifetime totals. Missing periods are excluded; coverage is shown for each reading.': 'Итоги с начала записи, а не за весь срок работы инвертора. Пропуски не учитываются; полнота данных указана для каждого показателя.',
      'All-time totals are not available yet. Day, week and month still work.': 'Общие итоги пока недоступны. Просмотр по дням, неделям и месяцам работает.',
      '{n}d': '{n}д', '{n}h': '{n}ч', '{n}m': '{n}мин', '{n}s': '{n}с',
      'Enter a valid date as DD/MM/YYYY, not in the future.': 'Введите корректную дату ДД/ММ/ГГГГ, не позднее сегодняшней.',
      'Mode': 'Режим', 'Mixed': 'Смешанный', 'No data': 'Нет данных', 'Unknown supply': 'Источник неизвестен', 'Mode not recorded': 'Режим не записан', 'Duration': 'Длительность',
      'Estimated source supplying the house': 'Расчётный источник питания дома',
      'Observed transitions; timing depends on polling. Gaps start 90 seconds after the last report.': 'Зафиксированные переходы; точность зависит от опроса. Пробелы начинаются через 90 секунд после последней отчётной записи.',
      'PV voltage (legacy)': 'Напряжение PV (архив)',
      'Solar total': 'Солнце · всего', 'PV1 power': 'Мощность PV1', 'PV2 power': 'Мощность PV2',
      'PV1 voltage': 'Напряжение PV1', 'PV2 voltage': 'Напряжение PV2',
      'PV1 current': 'Ток PV1', 'PV2 current': 'Ток PV2',
      'Waiting to charge': 'Ожидание зарядки', 'Discharging': 'Разрядка',
      'Estimated flow': 'Расчётный поток', 'Estimated': 'Расчёт',
      'Waiting for 40% charge before battery use resumes.': 'Ожидание заряда 40% для возобновления работы от батареи.',
      'Current': 'Ток', 'Solar current': 'Ток солнечных панелей', 'House current': 'Ток нагрузки дома',
      'Battery current (avg.)': 'Ток батареи (средний)', 'A (avg.)': 'A (сред.)',
      'Battery voltage': 'Напряжение батареи',
      'Communication lost': 'Связь потеряна',
      'Live inverter data is unavailable. Check the dongle, home Wi-Fi, or VPN connection.': 'Текущие данные инвертора недоступны. Проверьте адаптер, домашнюю сеть Wi-Fi или VPN-соединение.',
      'Unable to reach the data service. Check your internet connection or try again shortly.': 'Не удаётся связаться с сервисом данных. Проверьте подключение к интернету или повторите попытку позже.',
      'Showing last known readings — not live data.': 'Показаны последние полученные показания — это не текущие данные.',
      'No readings are available yet.': 'Показания пока недоступны.',
      'Daily summary': 'Итоги дня', 'Weekly summary': 'Итоги недели', 'Monthly summary': 'Итоги месяца',
      'Solar generated': 'Солнечная генерация', 'Grid consumed': 'Энергия из сети', 'House usage': 'Потребление дома', 'Battery supplied': 'Энергия от батареи', 'Solar to house': 'Солнечная энергия для дома',
      'Grid → House': 'Сеть → Дом', 'Grid → Battery': 'Сеть → Батарея',
      'Grid destinations are estimates. Total import can include inverter losses. Earlier readings retain their original estimates.': 'Распределение энергии из сети рассчитано приблизительно. Общее потребление из сети может включать потери инвертора. Для прежних записей сохранены исходные оценки.',
      'Grid import': 'Из сети',
      'Charging sources follow the inverter status. Power on each path is estimated.': 'Источники зарядки определяются по состоянию инвертора. Мощность каждого потока рассчитана приблизительно.',
      'Charging readings disagree': 'Расхождение в показаниях зарядки',
      'The reported sources leave about {power} of battery charging unexplained.': 'По показаниям источников не удаётся объяснить примерно {power} мощности зарядки батареи.',
      'Flagged minutes: {count}. Largest average difference: {power} on {date} at {time} (Athens time).': 'Количество минут с расхождением: {count}. Наибольшее среднее расхождение: {power} ({date}, {time} по афинскому времени).',
      'Flows estimated from inverter and solar power. Total import may include losses.': 'Потоки рассчитаны по мощности инвертора и солнечных панелей. Общее потребление из сети может включать потери.',
      'Grid flow breakdown incomplete.': 'Недостаточно данных для полного расчёта потоков из сети.',
      'Battery charged': 'Энергия в батарею', 'Not available': 'Недоступно',
      'Battery charged: energy into the battery (solar or grid), not remaining capacity.': 'Энергия в батарею — поступившая от солнца или сети энергия, а не оставшийся заряд.',
      '{duration} recorded': 'Записано {duration}', 'Estimated from recorded readings only; missing periods are excluded.': 'Оценка по записанным показаниям; периоды без данных не учитываются.',
      'Grid voltage': 'Напряжение сети', 'Voltage': 'Напряжение',
      'Language': 'Язык', 'Home · Energy': 'Дом · Энергия', 'Energy history · Home': 'История энергии · Дом',
      'Home energy overview': 'Обзор энергии дома', 'HOME ENERGY': 'ЭНЕРГИЯ ДОМА', 'Mode · ': 'Режим · ',
      'Inverter operating mode': 'Режим работы инвертора', 'History ↗': 'История ↗',
      'Home, at a glance': 'Дом с первого взгляда', 'Power flow': 'Потоки энергии',
      'Understand what powered your home.': 'Как ваш дом получал энергию.',
      'More measurements': 'Другие показатели', 'Chart view': 'Вид графика',
      'Mode timeline': 'История режимов', 'Later today': 'Позже сегодня',
      'House power information.': 'Энергоснабжение дома.', 'POWER OVERVIEW': 'ОБЗОР МОЩНОСТИ',
      'Solar': 'Солнце', 'Grid': 'Сеть', 'Grid (est.)': 'Сеть (расч.)', 'Battery': 'Батарея', 'House': 'Дом',
      'A connected view of your home.': 'Энергопотоки вашего дома.', 'Grid power': 'Мощность сети',
      'Solar production': 'Солнечная генерация', 'House consumption': 'Потребление дома', 'Total house load': 'Общая нагрузка дома',
      'Estimate unavailable': 'Расчёт недоступен', 'Estimated · house + battery': 'Расчёт · дом + батарея',
      'Some readings unavailable': 'Часть показаний недоступна', 'Waiting for fresh data': 'Ожидание новых данных',
      'Connection unavailable': 'Нет соединения', 'Last inverter report': 'Последние данные инвертора', 'Athens': 'Афины',
      'Waiting for inverter readings': 'Ожидание данных инвертора', 'Power On': 'Включение', 'Standby': 'Ожидание',
      'Bypass': 'Байпас', 'Charging': 'Зарядка', 'Fault': 'Ошибка', 'Connecting': 'Подключение', 'Waiting for readings': 'Ожидание показаний',
      '← Overview': '← Обзор', 'Energy history': 'История энергии', 'Your home, over time.': 'Энергия вашего дома во времени.',
      'Day': 'День', 'Week': 'Неделя', 'Month': 'Месяц', 'Athens time': 'Время Афин', 'Select all': 'Выбрать всё', 'Clear all': 'Снять выбор',
      'Average over': 'Усреднение', 'Auto': 'Авто', '1 minute': '1 минута', '5 minutes': '5 минут', '15 minutes': '15 минут', '1 hour': '1 час',
      'Loading history…': 'Загрузка истории…', 'History is unavailable. Please try again shortly.': 'История недоступна. Попробуйте позже.',
      'Refreshing…': 'Обновление…', 'Refresh': 'Обновить', 'No report': 'Нет данных', 'Hourly averages': 'Средние за час',
      '1-minute averages': 'Средние за 1 мин', '{n}-minute averages': 'Средние за {n} мин', 'No readings for this period.': 'За этот период нет показаний.',
      'Select one or more statistics to display their graphs.': 'Выберите показатели для отображения графиков.',
      'Power': 'Мощность', 'Battery charge': 'Заряд батареи', 'PV voltage': 'Напряжение PV', 'Battery power': 'Мощность батареи', 'Battery %': 'Батарея %',
      'Show peaks': 'Показать экстремумы', 'Max': 'Макс.', 'Min': 'Мин.',
      'Peaks of displayed averages · visible range': 'Экстремумы средних значений · видимый интервал',
      'Reset zoom': 'Сброс масштаба', 'Loading…': 'Загрузка…', 'History unavailable.': 'История недоступна.',
      'Hover or touch the chart to inspect an interval.': 'Наведите курсор или коснитесь графика для просмотра данных.',
      'No data collected in this period.': 'За этот период данные не собраны.', 'Choose date': 'Выбрать дату',
      'Previous period': 'Предыдущий период', 'Next period': 'Следующий период', 'Statistics': 'Показатели',
      'History period': 'Период истории', 'History charts': 'Графики истории', 'Energy readings': 'Показания энергии',
      'Illustrated home energy flow': 'Схема энергопотоков дома', 'Solar panels on a house connected to the grid and a home battery': 'Дом с солнечными панелями, сетью и батареей',
      '{title} chart. Use left and right arrows to inspect values.': 'График: {title}. Используйте стрелки влево и вправо для просмотра значений.',
      '{title} over time': '{title} во времени'
    },
    el: {
      'Design preview · simulated history, not live inverter data.': 'Προεπισκόπηση · υποθετικό ιστορικό, όχι ζωντανά δεδομένα μετατροπέα.',
      'Refresh available in {time}': 'Ανανέωση διαθέσιμη σε {time}',
      'Retry in {time}': 'Δοκιμή ξανά σε {time}',
      'Try again': 'Δοκιμή ξανά',
      'Snapshot loaded {time} · manual refresh': 'Φόρτωση στις {time} · χειροκίνητη ανανέωση',
      'Report window': 'Περίοδος αναφοράς', 'Selected period summary': 'Σύνοψη επιλεγμένης περιόδου',
      'Showing the report interval. Date controls return to normal browsing.': 'Εμφανίζεται το διάστημα της αναφοράς. Η επιλογή ημερομηνίας επαναφέρει την κανονική περιήγηση.',
      'Overview': 'Επισκόπηση', 'History': 'Ιστορικό', 'Main navigation': 'Κύρια πλοήγηση',
      'Management': 'Διαχείριση', 'Management · Home Energy': 'Διαχείριση · Home Energy',
      'Live · updated {seconds}s ago': 'Ζωντανά · ενημέρωση πριν από {seconds} δ',
      'Displayed statistics': 'Εμφανιζόμενα στοιχεία', 'Legacy readings': 'Παλαιές μετρήσεις',
      'Energy summaries. Scroll to see more.': 'Σύνοψη ενέργειας. Κάντε κύλιση για περισσότερα.',
      'Battery: + charging · − discharging': 'Μπαταρία: + φόρτιση · − εκφόρτιση',
      'Fit recorded time': 'Εστίαση στις καταγραφές', 'Rapid changes': 'Συχνές αλλαγές', '{n} changes': '{n} αλλαγές',
      'Electrical details': 'Ηλεκτρικά στοιχεία', 'PV channels, voltage and current': 'Κανάλια PV, τάση και ρεύμα',
      '{n} selected': '{n} επιλεγμένα',
      'Rapid changes are grouped. Select a block to zoom into individual intervals.': 'Οι συχνές αλλαγές ομαδοποιούνται. Επιλέξτε ένα τμήμα για να δείτε τα επιμέρους διαστήματα.',
      'Select an interval for exact times. Drag across the timeline to zoom.': 'Επιλέξτε διάστημα για ακριβείς ώρες. Σύρετε στη χρονογραμμή για μεγέθυνση.',
      'Inverter · ': 'Μετατροπέας · ', 'Off-Grid': 'Εκτός δικτύου',
      'House supply · {source}': 'Τροφοδοσία σπιτιού · {source}',
      'Not refreshed yet': 'Δεν ανανεώθηκε ακόμη',
      'Snapshot loaded {time} · refresh to update': 'Φόρτωση στις {time} · ανανεώστε για νέες μετρήσεις',
      'House supply': 'Τροφοδοσία σπιτιού', 'Zoom in': 'Μεγέθυνση', 'Upcoming': 'Αργότερα',
      'Start': 'Έναρξη', 'End': 'Λήξη', 'Previous interval': 'Προηγούμενο διάστημα', 'Next interval': 'Επόμενο διάστημα',
      'Select an interval to see its times.': 'Επιλέξτε ένα διάστημα για να δείτε τις ώρες του.',
      '{n} changes · select to zoom': '{n} αλλαγές · επιλέξτε για μεγέθυνση',
      'Striped blocks contain multiple changes. Select to zoom, or drag across the timeline.': 'Τα ριγέ τμήματα περιέχουν πολλές αλλαγές. Επιλέξτε για μεγέθυνση ή σύρετε πάνω στη χρονογραμμή.',
      'Today': 'Σήμερα',
      'Previous month': 'Προηγούμενος μήνας', 'Next month': 'Επόμενος μήνας', 'Close calendar': 'Κλείσιμο ημερολογίου',
      'Recorded data available': 'Υπάρχουν καταγεγραμμένα δεδομένα', 'No recorded data': 'Χωρίς καταγεγραμμένα δεδομένα', 'Future date': 'Μελλοντική ημερομηνία',
      'Loading recorded dates…': 'Φόρτωση ημερομηνιών με καταγραφές…', 'Recorded dates unavailable': 'Οι ημερομηνίες με καταγραφές δεν είναι διαθέσιμες',
      'A highlight means some readings exist, not a complete day.': 'Η επισήμανση δείχνει ότι υπάρχουν μετρήσεις, όχι απαραίτητα για ολόκληρη την ημέρα.',
      'Use arrow keys for days, Page Up or Page Down for months, and Escape to close.': 'Βέλη για ημέρες, Page Up ή Page Down για μήνες και Escape για κλείσιμο.',
      'All time': 'Σύνολο', 'Total recorded': 'Συνολική καταγεγραμμένη ενέργεια',
      'All available recorded history': 'Όλο το διαθέσιμο ιστορικό',
      'Monthly breakdown': 'Ανάλυση ανά μήνα', 'Grand total': 'Γενικό σύνολο',
      'Recorded energy · kWh': 'Καταγεγραμμένη ενέργεια · kWh',
      'Month in progress': 'Τρέχων μήνας', 'No recorded energy yet.': 'Δεν έχει καταγραφεί ακόμη ενέργεια.',
      '{percent} recorded · {duration}': '{percent} καταγραφή · {duration}',
      '{days} d - {hours} h': '{days} ημ. - {hours} ώρ.', '{hours} h': '{hours} ώρ.',
      '{percent} recorded': '{percent} καταγραφή',
      'Select a month to open its graphs. All values in kWh.': 'Επιλέξτε μήνα για τα γραφήματά του. Όλες οι τιμές σε kWh.',
      'Monthly energy totals. Scroll to see all columns.': 'Σύνολα ενέργειας ανά μήνα. Κάντε κύλιση για όλες τις στήλες.',
      'Monthly energy totals in kWh': 'Σύνολα ενέργειας ανά μήνα σε kWh',
      'Open {month} history': 'Άνοιγμα ιστορικού: {month}',
      'Totals since recording began, not inverter lifetime totals. Missing periods are excluded; coverage is shown for each reading.': 'Σύνολα από την έναρξη της καταγραφής, όχι από την πρώτη λειτουργία του μετατροπέα. Τα κενά εξαιρούνται· εμφανίζεται η κάλυψη κάθε μέτρησης.',
      'All-time totals are not available yet. Day, week and month still work.': 'Τα συνολικά δεδομένα δεν είναι ακόμη διαθέσιμα. Η ημέρα, η εβδομάδα και ο μήνας λειτουργούν κανονικά.',
      '{n}d': '{n}ημ', '{n}h': '{n}ω', '{n}m': '{n}λ', '{n}s': '{n}δ',
      'Enter a valid date as DD/MM/YYYY, not in the future.': 'Εισαγάγετε έγκυρη ημερομηνία ΗΗ/ΜΜ/ΕΕΕΕ, όχι στο μέλλον.',
      'Mode': 'Λειτουργία', 'Mixed': 'Μικτή', 'No data': 'Χωρίς δεδομένα', 'Unknown supply': 'Άγνωστη πηγή', 'Mode not recorded': 'Δεν καταγράφηκε', 'Duration': 'Διάρκεια',
      'Estimated source supplying the house': 'Εκτιμώμενη πηγή τροφοδοσίας σπιτιού',
      'Observed transitions; timing depends on polling. Gaps start 90 seconds after the last report.': 'Καταγεγραμμένες μεταβάσεις· η ακρίβεια εξαρτάται από τη συχνότητα λήψης. Τα κενά ξεκινούν 90 δευτερόλεπτα μετά την τελευταία αναφορά.',
      'PV voltage (legacy)': 'Τάση PV (παλαιά δεδομένα)',
      'Solar total': 'Ηλιακή · σύνολο', 'PV1 power': 'Ισχύς PV1', 'PV2 power': 'Ισχύς PV2',
      'PV1 voltage': 'Τάση PV1', 'PV2 voltage': 'Τάση PV2',
      'PV1 current': 'Ρεύμα PV1', 'PV2 current': 'Ρεύμα PV2',
      'Waiting to charge': 'Αναμονή φόρτισης', 'Discharging': 'Εκφόρτιση',
      'Estimated flow': 'Εκτιμώμενη ροή', 'Estimated': 'Εκτίμηση',
      'Waiting for 40% charge before battery use resumes.': 'Αναμονή φόρτισης στο 40% για επαναφορά της χρήσης μπαταρίας.',
      'Current': 'Ένταση ρεύματος', 'Solar current': 'Ρεύμα φωτοβολταϊκών', 'House current': 'Ρεύμα σπιτιού',
      'Battery current (avg.)': 'Ρεύμα μπαταρίας (μέσο)', 'A (avg.)': 'A (μέσο)',
      'Battery voltage': 'Τάση μπαταρίας',
      'Communication lost': 'Η επικοινωνία χάθηκε',
      'Live inverter data is unavailable. Check the dongle, home Wi-Fi, or VPN connection.': 'Τα ζωντανά δεδομένα του μετατροπέα δεν είναι διαθέσιμα. Ελέγξτε τον προσαρμογέα, το οικιακό Wi-Fi ή τη σύνδεση VPN.',
      'Unable to reach the data service. Check your internet connection or try again shortly.': 'Δεν είναι δυνατή η σύνδεση με την υπηρεσία δεδομένων. Ελέγξτε τη σύνδεσή σας στο διαδίκτυο ή δοκιμάστε ξανά σε λίγο.',
      'Showing last known readings — not live data.': 'Εμφανίζονται οι τελευταίες γνωστές μετρήσεις — όχι ζωντανά δεδομένα.',
      'No readings are available yet.': 'Δεν υπάρχουν ακόμη διαθέσιμες μετρήσεις.',
      'Daily summary': 'Ημερήσια σύνοψη', 'Weekly summary': 'Εβδομαδιαία σύνοψη', 'Monthly summary': 'Μηνιαία σύνοψη',
      'Solar generated': 'Ηλιακή παραγωγή', 'Grid consumed': 'Ενέργεια από το δίκτυο', 'House usage': 'Κατανάλωση σπιτιού', 'Battery supplied': 'Ενέργεια από μπαταρία', 'Solar to house': 'Ηλιακή ενέργεια στο σπίτι',
      'Grid → House': 'Δίκτυο → Σπίτι', 'Grid → Battery': 'Δίκτυο → Μπαταρία',
      'Grid destinations are estimates. Total import can include inverter losses. Earlier readings retain their original estimates.': 'Η κατανομή της ενέργειας από το δίκτυο είναι εκτίμηση. Η συνολική απορρόφηση μπορεί να περιλαμβάνει απώλειες του αντιστροφέα. Οι παλαιότερες καταγραφές διατηρούν τις αρχικές τους εκτιμήσεις.',
      'Grid import': 'Από το δίκτυο',
      'Charging sources follow the inverter status. Power on each path is estimated.': 'Οι πηγές φόρτισης προκύπτουν από την κατάσταση του αντιστροφέα. Η ισχύς κάθε ροής εκτιμάται.',
      'Charging readings disagree': 'Απόκλιση στις μετρήσεις φόρτισης',
      'The reported sources leave about {power} of battery charging unexplained.': 'Οι ενδείξεις των πηγών φόρτισης δεν εξηγούν περίπου {power} από την ισχύ φόρτισης της μπαταρίας.',
      'Flagged minutes: {count}. Largest average difference: {power} on {date} at {time} (Athens time).': 'Λεπτά με απόκλιση: {count}. Μεγαλύτερη μέση απόκλιση: {power} στις {date}, ώρα {time} (ώρα Αθήνας).',
      'Flows estimated from inverter and solar power. Total import may include losses.': 'Οι ροές εκτιμώνται από την ισχύ του αντιστροφέα και των φωτοβολταϊκών. Η συνολική απορρόφηση μπορεί να περιλαμβάνει απώλειες.',
      'Grid flow breakdown incomplete.': 'Ανεπαρκή δεδομένα για την πλήρη κατανομή της ισχύος από το δίκτυο.',
      'Battery charged': 'Ενέργεια προς μπαταρία', 'Not available': 'Μη διαθέσιμο',
      'Battery charged: energy into the battery (solar or grid), not remaining capacity.': 'Ενέργεια προς μπαταρία: ενέργεια φόρτισης από τον ήλιο ή το δίκτυο, όχι η υπολειπόμενη χωρητικότητα.',
      '{duration} recorded': '{duration} καταγραφής', 'Estimated from recorded readings only; missing periods are excluded.': 'Εκτίμηση από τις καταγεγραμμένες μετρήσεις· τα διαστήματα χωρίς δεδομένα εξαιρούνται.',
      'Grid voltage': 'Τάση δικτύου', 'Voltage': 'Τάση',
      'Language': 'Γλώσσα', 'Home · Energy': 'Σπίτι · Ενέργεια', 'Energy history · Home': 'Ιστορικό ενέργειας · Σπίτι',
      'Home energy overview': 'Επισκόπηση ενέργειας σπιτιού', 'HOME ENERGY': 'ΕΝΕΡΓΕΙΑ ΣΠΙΤΙΟΥ', 'Mode · ': 'Λειτουργία · ',
      'Inverter operating mode': 'Λειτουργία μετατροπέα', 'History ↗': 'Ιστορικό ↗',
      'Home, at a glance': 'Το σπίτι, με μια ματιά', 'Power flow': 'Ροή ενέργειας',
      'Understand what powered your home.': 'Δείτε τι τροφοδότησε το σπίτι σας.',
      'More measurements': 'Περισσότερες μετρήσεις', 'Chart view': 'Προβολή γραφήματος',
      'Mode timeline': 'Ιστορικό λειτουργίας', 'Later today': 'Αργότερα σήμερα',
      'House power information.': 'Ενέργεια του σπιτιού.', 'POWER OVERVIEW': 'ΕΠΙΣΚΟΠΗΣΗ ΙΣΧΥΟΣ',
      'Solar': 'Ηλιακή', 'Grid': 'Δίκτυο', 'Grid (est.)': 'Δίκτυο (εκτ.)', 'Battery': 'Μπαταρία', 'House': 'Σπίτι',
      'A connected view of your home.': 'Οι ροές ενέργειας του σπιτιού σας.', 'Grid power': 'Ισχύς δικτύου',
      'Solar production': 'Ηλιακή παραγωγή', 'House consumption': 'Κατανάλωση σπιτιού', 'Total house load': 'Συνολικό φορτίο σπιτιού',
      'Estimate unavailable': 'Μη διαθέσιμη εκτίμηση', 'Estimated · house + battery': 'Εκτίμηση · σπίτι + μπαταρία',
      'Some readings unavailable': 'Ορισμένες μετρήσεις δεν είναι διαθέσιμες', 'Waiting for fresh data': 'Αναμονή νέων δεδομένων',
      'Connection unavailable': 'Δεν υπάρχει σύνδεση', 'Last inverter report': 'Τελευταία αναφορά μετατροπέα', 'Athens': 'Αθήνα',
      'Waiting for inverter readings': 'Αναμονή μετρήσεων μετατροπέα', 'Power On': 'Εκκίνηση', 'Standby': 'Αναμονή',
      'Bypass': 'Παράκαμψη', 'Charging': 'Φόρτιση', 'Fault': 'Σφάλμα', 'Connecting': 'Σύνδεση', 'Waiting for readings': 'Αναμονή μετρήσεων',
      '← Overview': '← Επισκόπηση', 'Energy history': 'Ιστορικό ενέργειας', 'Your home, over time.': 'Η ενέργεια του σπιτιού σας διαχρονικά.',
      'Day': 'Ημέρα', 'Week': 'Εβδομάδα', 'Month': 'Μήνας', 'Athens time': 'Ώρα Αθήνας', 'Select all': 'Επιλογή όλων', 'Clear all': 'Αποεπιλογή όλων',
      'Average over': 'Μέσος όρος ανά', 'Auto': 'Αυτόματα', '1 minute': '1 λεπτό', '5 minutes': '5 λεπτά', '15 minutes': '15 λεπτά', '1 hour': '1 ώρα',
      'Loading history…': 'Φόρτωση ιστορικού…', 'History is unavailable. Please try again shortly.': 'Το ιστορικό δεν είναι διαθέσιμο. Δοκιμάστε ξανά σε λίγο.',
      'Refreshing…': 'Ανανέωση…', 'Refresh': 'Ανανέωση', 'No report': 'Χωρίς δεδομένα', 'Hourly averages': 'Ωριαίοι μέσοι όροι',
      '1-minute averages': 'Μέσοι όροι 1 λεπτού', '{n}-minute averages': 'Μέσοι όροι {n} λεπτών', 'No readings for this period.': 'Δεν υπάρχουν μετρήσεις για αυτή την περίοδο.',
      'Select one or more statistics to display their graphs.': 'Επιλέξτε μετρήσεις για να εμφανιστούν τα γραφήματα.',
      'Power': 'Ισχύς', 'Battery charge': 'Φόρτιση μπαταρίας', 'PV voltage': 'Τάση PV', 'Battery power': 'Ισχύς μπαταρίας', 'Battery %': 'Μπαταρία %',
      'Show peaks': 'Εμφάνιση ακρότατων', 'Max': 'Μέγ.', 'Min': 'Ελάχ.',
      'Peaks of displayed averages · visible range': 'Ακρότατα μέσων τιμών · ορατό διάστημα',
      'Reset zoom': 'Επαναφορά ζουμ', 'Loading…': 'Φόρτωση…', 'History unavailable.': 'Το ιστορικό δεν είναι διαθέσιμο.',
      'Hover or touch the chart to inspect an interval.': 'Τοποθετήστε τον δείκτη ή αγγίξτε το γράφημα για λεπτομέρειες.',
      'No data collected in this period.': 'Δεν συλλέχθηκαν δεδομένα σε αυτή την περίοδο.', 'Choose date': 'Επιλογή ημερομηνίας',
      'Previous period': 'Προηγούμενη περίοδος', 'Next period': 'Επόμενη περίοδος', 'Statistics': 'Μετρήσεις',
      'History period': 'Περίοδος ιστορικού', 'History charts': 'Γραφήματα ιστορικού', 'Energy readings': 'Ενεργειακές μετρήσεις',
      'Illustrated home energy flow': 'Διάγραμμα ροής ενέργειας σπιτιού', 'Solar panels on a house connected to the grid and a home battery': 'Σπίτι με φωτοβολταϊκά, δίκτυο και μπαταρία',
      '{title} chart. Use left and right arrows to inspect values.': 'Γράφημα: {title}. Χρησιμοποιήστε τα βέλη για προβολή τιμών.',
      '{title} over time': '{title} διαχρονικά'
    }
  };
  let language = 'en';
  try { const saved = localStorage.getItem('homeenergy-language'); if (['en', 'ru', 'el'].includes(saved)) language = saved; } catch { /* Storage may be blocked. */ }
  const t = (key, values = {}) => (translations[language]?.[key] ?? key).replace(/\{(\w+)\}/g, (match, name) => values[name] ?? match);
  // Only translate explicit text nodes so live readings and SVGs stay intact.
  const selectors = ['.brand-sub', '.mode-badge', '.history-nav a', '.intro h1', '.intro p', '.scene-heading>span:last-child', '.scene-label>div', '.scene-caption', '.metric-top>span:first-child', '.metric.load p', '.back', '[data-period]', '.date-controls>span', '#today', '#select-all', '#clear-all', 'label[for="averaging"]', '#averaging option'];
  const texts = selectors.flatMap(selector => [...document.querySelectorAll(selector)].map(element => {
    const node = [...element.childNodes].find(child => child.nodeType === Node.TEXT_NODE && child.textContent.trim());
    return node ? { node, key: node.textContent } : null;
  }).filter(Boolean));
  const attributes = [...document.querySelectorAll('[aria-label], [title]')].flatMap(element => ['aria-label', 'title'].filter(name => element.hasAttribute(name)).map(name => ({ element, name, key: element.getAttribute(name) })));
  const pageTitle = document.title;
  const languageNames = { en: 'English', ru: 'Русский', el: 'Ελληνικά' };
  const control = document.createElement('div');
  control.className = 'language-control';
  function icon(shapes, className = '') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const attributes = {
      viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.6',
      'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true',
      focusable: 'false', class: className
    };
    for (const [name, value] of Object.entries(attributes)) svg.setAttribute(name, value);
    for (const [tag, attributes] of shapes) {
      const shape = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attributes)) shape.setAttribute(name, value);
      svg.append(shape);
    }
    return svg;
  }
  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.id = 'language';
  trigger.className = 'language-trigger';
  trigger.setAttribute('aria-haspopup', 'menu');
  trigger.setAttribute('aria-expanded', 'false');
  trigger.setAttribute('aria-controls', 'language-menu');
  const languageName = document.createElement('span');
  languageName.className = 'language-name';
  trigger.append(icon([
    ['circle', { cx: '12', cy: '12', r: '9' }],
    ['ellipse', { cx: '12', cy: '12', rx: '4', ry: '9' }],
    ['path', { d: 'M3 12h18' }]
  ]), languageName, icon([['path', { d: 'm7 10 5 5 5-5' }]], 'language-chevron'));
  const languageShort = document.createElement('span');
  languageShort.className = 'language-short';
  languageShort.setAttribute('aria-hidden', 'true');
  trigger.append(languageShort);
  const menu = document.createElement('div');
  menu.id = 'language-menu';
  menu.className = 'language-menu';
  menu.setAttribute('role', 'menu');
  menu.hidden = true;
  const options = Object.entries(languageNames).map(([value, name]) => {
    const option = document.createElement('button');
    option.type = 'button';
    option.dataset.language = value;
    option.tabIndex = -1;
    option.setAttribute('role', 'menuitemradio');
    const code = document.createElement('span');
    code.className = 'language-code';
    code.textContent = value.toUpperCase();
    code.setAttribute('aria-hidden', 'true');
    const label = document.createElement('span');
    label.textContent = name;
    label.setAttribute('lang', value);
    option.append(code, label, icon([['path', { d: 'm5 12 4 4L19 6' }]], 'language-check'));
    menu.append(option);
    return option;
  });
  control.append(trigger, menu);
  const themeToggle = document.querySelector('header .theme-toggle');
  if (themeToggle) {
    const utilities = document.createElement('div'); utilities.className = 'header-utilities';
    utilities.append(control, themeToggle);
    document.querySelector('header').append(utilities);
  } else document.querySelector('header').append(control);
  function apply() {
    document.documentElement.lang = language;
    document.title = t(pageTitle);
    languageName.textContent = languageNames[language];
    languageShort.textContent = language.toUpperCase();
    languageName.setAttribute('lang', language);
    trigger.setAttribute('aria-label', `${t('Language')}: ${languageNames[language]}`);
    menu.setAttribute('aria-label', t('Language'));
    options.forEach(option => option.setAttribute('aria-checked', String(option.dataset.language === language)));
    texts.forEach(({ node, key }) => { node.textContent = t(key); });
    attributes.forEach(({ element, name, key }) => element.setAttribute(name, t(key)));
    document.querySelectorAll('[data-i18n]').forEach(element => { element.textContent = t(element.dataset.i18n); });
  }
  function closeMenu(restoreFocus = false) {
    menu.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    if (restoreFocus) trigger.focus();
  }
  function openMenu(index = 0) {
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    options[index].focus();
  }
  trigger.addEventListener('click', () => {
    if (menu.hidden) openMenu();
    else closeMenu(true);
  });
  trigger.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      openMenu(event.key === 'ArrowUp' ? options.length - 1 : 0);
    }
  });
  options.forEach(option => option.addEventListener('click', () => {
    const next = option.dataset.language;
    if (!Object.hasOwn(languageNames, next)) return;
    language = next;
    try { localStorage.setItem('homeenergy-language', language); } catch { /* Still works for this page. */ }
    apply();
    closeMenu(true);
    window.dispatchEvent(new Event('languagechange'));
  }));
  menu.addEventListener('keydown', event => {
    const index = options.indexOf(document.activeElement);
    if (event.key === 'Escape' || event.key === 'Tab') {
      // Let normal Tab navigation continue from the trigger, not a hidden item.
      if (event.key === 'Escape') event.preventDefault();
      closeMenu(true);
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1
        : (index + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length;
      options[next].focus();
    } else if (event.key.length === 1 && !event.altKey && !event.ctrlKey && !event.metaKey && event.key !== ' ') {
      const key = event.key.toLocaleLowerCase();
      for (let offset = 1; offset <= options.length; offset += 1) {
        const option = options[(index + offset) % options.length];
        const code = option.dataset.language;
        if (code.startsWith(key) || languageNames[code].toLocaleLowerCase().startsWith(key)) {
          event.preventDefault();
          option.focus();
          break;
        }
      }
    }
  });
  document.addEventListener('pointerdown', event => {
    if (!menu.hidden && !control.contains(event.target)) closeMenu();
  });
  control.addEventListener('focusout', event => {
    if (!control.contains(event.relatedTarget)) closeMenu();
  });
  apply();
  return { t, get locale() { return { en: 'en-GB', ru: 'ru-RU', el: 'el-GR' }[language]; } };
})();

if (document.querySelector('.energy-scene')) {
// Operational status belongs beside freshness, not in the primary navigation.
document.querySelector('.intro-status').append(document.querySelector('.header-status'));
const { t } = window.energyI18n;
// Simulation is limited to the local preview. Production reads the allowlisted endpoint.
const demo = location.hostname === '127.0.0.1' && location.port === '8766';
const samples = [
  { grid: 535, pv: 0, load: 563, battery: 0, soc: 20, battery_voltage: 49.8, pv_voltage: 34.7, grid_voltage: 234.5, pv_current: 0, battery_current: 0, load_current: 3.1, mode: 'Mains' },
  { grid: 0, pv: 1580, load: 910, battery: 670, soc: 84, battery_voltage: 53.2, pv_voltage: 382.9, grid_voltage: 232, pv_current: 4.1, battery_current: 12.7, load_current: 4.5, mode: 'Off-Grid' },
  { grid: 0, pv: 410, load: 910, battery: -500, soc: 84, battery_voltage: 52.6, pv_voltage: 360, grid_voltage: 232, pv_current: 1.1, battery_current: -9.5, load_current: 4.5, mode: 'Off-Grid' },
  { grid: 0, pv: 0, load: 940, battery: -940, soc: 64, battery_voltage: 51.9, pv_voltage: 31, grid_voltage: 232, pv_current: 0, battery_current: -18, load_current: 4.8, mode: 'Off-Grid' },
  // Deliberately large synthetic values exercise narrow layouts, not equipment limits.
  { grid: 0, pv: 12340, load: 19870, battery: -7530, soc: 100, battery_voltage: 52.9, pv_voltage: 382.9, grid_voltage: 234.5, pv_current: 32.2, battery_current: -142.3, load_current: 84.7, mode: 'Off-Grid' },
];
// Explicitly synthetic channel values for the loopback-only preview.
samples.forEach(sample => {
  sample.grid_house = sample.grid;
  sample.grid_battery = 0;
  for (const channel of [1, 2]) {
    const power = sample.pv * (channel === 1 ? .6 : .4);
    const voltage = sample.pv ? (channel === 1 ? 382.9 : 237.2) : 30;
    Object.assign(sample, { [`pv${channel}_power`]: power, [`pv${channel}_voltage`]: voltage,
      [`pv${channel}_current`]: power / voltage });
  }
});
const pvChannelViews = [];
function createChannelReading(key, unit) {
  const line = document.createElement('span'); line.className = 'channel-reading';
  const value = document.createElement('b'); value.dataset.value = key;
  const suffix = document.createElement('small'); suffix.textContent = unit;
  line.append(value, document.createTextNode(' '), suffix);
  return line;
}
for (const selector of ['.solar-label>div', '.metric.solar']) {
  const parent = document.querySelector(selector);
  parent.querySelector('[data-value="pv_voltage"]').parentElement.remove();
  const channels = document.createElement('div'); channels.className = 'pv-channels';
  for (const channel of [1, 2]) {
    const row = document.createElement('div'); row.className = 'pv-channel';
    const name = document.createElement('strong'); name.textContent = `PV${channel}`;
    const power = createChannelReading(`pv${channel}_power`, 'W'); power.className = 'pv-channel-power';
    const details = document.createElement('span'); details.className = 'pv-channel-details';
    const voltage = createChannelReading(`pv${channel}_voltage`, 'V');
    const current = createChannelReading(`pv${channel}_current`, 'A');
    details.append(voltage, current);
    row.append(name, power, details); channels.append(row);
    pvChannelViews.push({ channel, power, voltage, current });
  }
  parent.append(channels);
}
let sampleIndex = 0;
const currentReadings = [];
for (const [name, key, label] of [
  ['battery', 'battery_current', 'Battery current (avg.)'],
  ['load', 'load_current', 'House current'],
]) {
  for (const [selector, tag] of [[`.${name}-label>div`, 'span'], [`.metric.${name}`, 'p']]) {
    if (name === 'battery' && tag === 'p') continue;
    const line = document.createElement(tag);
    line.className = 'current-reading';
    const value = document.createElement('b'); value.dataset.value = key;
    const unit = document.createElement('small');
    line.append(value, document.createTextNode(' '), unit);
    const parent = document.querySelector(selector);
    const meter = parent.querySelector('.meter');
    parent.insertBefore(line, meter);
    currentReadings.push({ line, unit, label, key, battery: name === 'battery' });
  }
}
const batteryVoltageReadings = [];
for (const [selector, tag] of [['.battery-label>div', 'span'], ['.metric.battery', 'p']]) {
  const line = document.createElement(tag);
  line.className = 'voltage-reading';
  const value = document.createElement('b'); value.dataset.value = 'battery_voltage';
  const unit = document.createElement('small'); unit.textContent = 'V';
  line.append(value, document.createTextNode(' '), unit);
  const parent = document.querySelector(selector);
  parent.insertBefore(line, parent.querySelector('.current-reading, .meter'));
  batteryVoltageReadings.push(line);
}
// Existing illustration stays decorative; paths attach to the actual card edges.
const scene = document.querySelector('.energy-scene');
const svgNS = 'http://www.w3.org/2000/svg';
function svgElement(tag, attributes = {}) {
  const element = document.createElementNS(svgNS, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}
const icons = {
  grid: 'M13 2 4 14h7l-1 8 10-13h-7l1-7Z',
  solar: 'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  battery: 'M3 7h16v10H3V7Zm16 3h2v4h-2M6 10v4m3-4v4m3-4v4',
  load: 'm3 11 9-8 9 8M5 10v11h14V10M10 21v-7h4v7',
};
for (const [name, d] of Object.entries(icons)) {
  document.querySelectorAll(`.${name}-label .mini-icon, .metric.${name} .symbol`).forEach(holder => {
    const icon = svgElement('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
    icon.append(svgElement('path', { d })); holder.replaceChildren(icon);
  });
}
// Decorative quantity icons are created once; readings and units remain text.
const measurementPaths = {
  power: 'm13 3-8 10h6l-1 8 9-11h-6l1-7Z',
  voltage: 'M4 18a9 9 0 1 1 16 0M4 18h16M12 13l4-5M5 11l2 1m10 0 2-1M12 4v2',
  current: 'M3 12h18m-4-4 4 4-4 4M4 7h4m-4 10h4',
  charge: icons.battery,
};
function measurementKind(key) {
  return key === 'soc' ? 'charge' : key.endsWith('_voltage') ? 'voltage'
    : key.endsWith('_current') ? 'current' : 'power';
}
function createMeasurementIcon(kind) {
  const icon = svgElement('svg', { class: 'measurement-icon', viewBox: '0 0 24 24',
    fill: 'none', stroke: 'currentColor', 'stroke-width': '1.7', 'stroke-linecap': 'round',
    'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false' });
  icon.append(svgElement('path', { d: measurementPaths[kind] }));
  return icon;
}
document.querySelectorAll('.scene-label [data-value], .metric [data-value]').forEach(value => {
  value.parentElement.prepend(createMeasurementIcon(measurementKind(value.dataset.value)));
});
const flowAnimation = window.energyComets.create(scene);
let paused = false;
const pauseButton = document.querySelector('#pause');
pauseButton.hidden = !demo;
document.querySelector('.disclaimer').hidden = !demo;
function updateDate() { document.querySelector('#date').textContent = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'Europe/Athens' }).format(new Date()); }
updateDate();
function formatPower(watts) {
  if (!Number.isFinite(watts)) return { value: '—', unit: 'W' };
  const kilo = Math.abs(watts) >= 1000;
  return { value: new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: kilo ? 2 : 0, useGrouping: false }).format(kilo ? watts / 1000 : watts), unit: kilo ? 'kW' : 'W' };
}
function render(sample, chargingRouting) {
  batteryVoltageReadings.forEach(line => {
    line.title = t('Battery voltage');
    const value = Number.isFinite(sample.battery_voltage)
      ? new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 1 }).format(sample.battery_voltage) : '—';
    line.setAttribute('aria-label', `${t('Battery voltage')}: ${value} V`);
  });
  currentReadings.forEach(({ line, unit, label, key, battery }) => {
    line.title = t(label);
    unit.textContent = battery ? t('A (avg.)') : 'A';
    line.hidden = false;
  });
  // Dashboard convention: positive = charging, negative = discharging.
  const mode = demo ? sample.mode : latest?.mode;
  const state = window.energyFlowState(sample, mode, chargingRouting);
  const supply = window.energySupplyLabel(sample, state);
  document.querySelector('#supply-status').textContent = t('House supply · {source}', { source: t(supply) });
  document.body.dataset.activeSource = { Grid: 'grid', Solar: 'solar', Battery: 'battery' }[supply] || '';
  document.body.dataset.batteryState = state.batteryState;
  document.querySelectorAll('.battery-status').forEach(element => {
    element.textContent = t(state.batteryLabel);
    element.title = state.batteryState === 'waiting' ? t('Waiting for 40% charge before battery use resumes.') : '';
  });
  document.querySelectorAll('.battery-watts').forEach(element => { element.hidden = false; });
  const values = sample;
  document.querySelectorAll('[data-value]').forEach(element => {
    const key = element.dataset.value;
    if (key === 'soc') {
      element.textContent = values[key] ?? '—';
    } else if (key.endsWith('_voltage') || key.endsWith('_current')) {
      element.textContent = Number.isFinite(values[key]) ? new Intl.NumberFormat(window.energyI18n.locale, { maximumFractionDigits: 1 }).format(values[key]) : '—';
    } else {
      const power = formatPower(key === 'grid_battery' && chargingRouting !== undefined ? state.gridBatteryEstimate : values[key]);
      element.textContent = power.value;
      element.nextElementSibling.textContent = power.unit;
    }
  });
  for (const { channel, power, voltage, current } of pvChannelViews) {
    power.title = t(`PV${channel} power`);
    voltage.title = t(`PV${channel} voltage`);
    current.title = t(`PV${channel} current`);
  }
  document.querySelectorAll('#charge-bar, .scene-charge-bar').forEach(element => { element.style.width = `${Math.max(0, Math.min(100, sample.soc ?? 0))}%`; });
  let gridDescription = 'Estimated flow';
  if (!Number.isFinite(values.grid_house) || !Number.isFinite(values.grid_battery) || !Number.isFinite(state.gridBatteryEstimate)) {
    gridDescription = 'Grid flow breakdown incomplete.';
  } else if (chargingRouting !== undefined) {
    gridDescription = 'Charging sources follow the inverter status. Power on each path is estimated.';
  } else if (Object.hasOwn(values, 'bridge')) {
    gridDescription = 'Flows estimated from inverter and solar power. Total import may include losses.';
  }
  document.querySelector('#grid-state').textContent = t(gridDescription);
  document.querySelectorAll('.metric:not(.battery) .meter').forEach(element => { element.hidden = true; });
  flowAnimation.setState(state);
  if (demo) {
    document.querySelector('#operating-mode').textContent = t(window.energyModeLabel(mode));
    document.body.dataset.connection = 'live';
    flowAnimation.setEnabled(!document.body.classList.contains('paused'));
  }
  if (demo) document.querySelector('#freshness').textContent = `Sample updated ${new Date().toLocaleTimeString()}`;
}
pauseButton.addEventListener('click', () => {
  paused = !paused;
  document.body.classList.toggle('paused', paused);
  flowAnimation.setEnabled(!paused);
  pauseButton.textContent = paused ? 'Resume demo' : 'Pause demo';
  document.querySelector('#scene-status').textContent = paused ? 'Sample flow paused' : 'Sample energy flow';
  if (paused) document.querySelector('#freshness').textContent = 'Sample updates paused';
  else render(samples[sampleIndex]);
});
let latest = null;
// Retain one complete, timestamped snapshot in memory, never merge old/new fields.
let displayed = null;
let requestFailed = false;
let activeRequest = null;
let suspended = document.hidden;
let lastModel = null;
const connection = window.energyConnectionStatus;
const connectionView = connection.create({ scene, retry: () => refresh() });
const chargingNotice = document.querySelector('#charging-discrepancy');
function updateChargingNotice(routing) {
  const watts = routing?.discrepancy_w;
  chargingNotice.hidden = routing?.persistent !== true || !Number.isFinite(watts) || watts <= 0;
  if (chargingNotice.hidden) return;
  const { value, unit } = formatPower(watts);
  const detail = t('The reported sources leave about {power} of battery charging unexplained.', { power: `${value} ${unit}` });
  const message = chargingNotice.querySelector('span');
  if (message.textContent !== detail) message.textContent = detail;
}
function updateStatus() {
  if (suspended || document.hidden) return;
  const now = Date.now() / 1000;
  // While rechecking a backgrounded tab, keep any existing warning in place.
  // Elapsed time in the background is not a new connection observation.
  const previous = activeRequest?.beforeResume;
  const model = previous ?? connection.assess({ latest, requestFailed, online: navigator.onLine, now });
  lastModel = model;
  const refreshing = previous?.kind === 'live';
  const status = model.status;
  const labels = { live: '', partial: 'Some readings unavailable', stale: 'Waiting for fresh data', offline: 'Connection unavailable' };
  const communicationLost = model.lost;
  document.body.classList.toggle('communication-lost', communicationLost);
  connectionView.update(model, { now, readings: displayed, pending: Boolean(activeRequest) });
  if (previous?.fresh) {
    scene.querySelector('.scene-caption').textContent = connection.translate(document.documentElement.lang, 'lastKnown');
  }
  updateChargingNotice(model.fresh && displayed === latest ? latest?.charging_routing : null);
  if (communicationLost) {
    document.body.dataset.batteryState = 'unknown';
    document.querySelectorAll('.battery-status').forEach(element => {
      element.textContent = connection.translate(document.documentElement.lang, 'lastBattery');
      element.title = '';
    });
  }
  document.body.dataset.connection = refreshing ? 'refreshing' : status;
  // A fresh bridge-era snapshot identifies each supported route even if another is unknown.
  const animate = !previous && model.fresh && displayed === latest && (status === 'live' || Object.hasOwn(latest.values, 'bridge'));
  document.body.classList.toggle('paused', !animate);
  flowAnimation.setEnabled(animate);
  document.querySelector('.demo').lastChild.textContent = ` ${t(labels[status])}`;
  document.querySelector('#scene-status').textContent = t(labels[status]);
  document.querySelector('.demo').style.display = 'none';
  document.querySelector('#scene-status').parentElement.style.visibility = 'hidden';
  const mode = ['live', 'partial'].includes(status) ? latest?.mode : null;
  document.querySelector('#supply-status').hidden = !model.fresh;
  document.querySelector('.mode-badge').hidden = !model.fresh;
  if (!['live', 'partial'].includes(status)) {
    document.body.dataset.activeSource = '';
    document.querySelector('#supply-status').textContent = t(labels[status]);
  }
  document.querySelector('#operating-mode').textContent = t(window.energyModeLabel(mode));
  document.querySelector('#freshness').textContent = displayed?.updated_at
    ? `${t('Last inverter report')} ${new Date(displayed.updated_at * 1000).toLocaleTimeString('en-GB', { timeZone: 'Europe/Athens' })} (${new Date(displayed.updated_at * 1000).toLocaleDateString('en-GB', { timeZone: 'Europe/Athens' })}) · ${t('Athens')}`
    : t('Waiting for inverter readings');
  const liveStatus = document.querySelector('#live-status');
  if (liveStatus) {
    // Keep the date and mode on the same row when the shorter label appears.
    if (refreshing && liveStatus.dataset.state === 'live') {
      liveStatus.style.setProperty('--live-width', liveStatus.getBoundingClientRect().width + 'px');
    }
    liveStatus.hidden = status !== 'live';
    liveStatus.textContent = refreshing ? t('Refreshing…') : status === 'live'
      ? t('Live · updated {seconds}s ago', { seconds: Math.max(0, Math.floor(now - latest.updated_at)) })
      : t(labels[status] || 'Connection unavailable');
    liveStatus.dataset.state = refreshing ? 'refreshing' : status;
  }
}
function cancelRequest() {
  const request = activeRequest;
  activeRequest = null;
  request?.controller.abort();
}
async function refresh({ resuming = false } = {}) {
  if (activeRequest || suspended || document.hidden) return;
  const controller = new AbortController();
  const request = { controller, beforeResume: resuming ? lastModel : null };
  activeRequest = request;
  const timeout = setTimeout(() => controller.abort(), 8000);
  updateStatus();
  try {
    const response = await fetch('/api/energy', { cache: 'no-store', signal: controller.signal });
    if (!response.ok) throw new Error('Unavailable');
    const data = await response.json();
    if (activeRequest !== request) return;
    if (!data.values || !Number.isFinite(data.generated_at) ||
        !(data.updated_at === null || Number.isFinite(data.updated_at)) ||
        !['live', 'partial', 'stale', 'offline'].includes(data.status) ||
        !['grid', 'pv', 'soc', 'battery', 'load'].every(key => data.values[key] === null || Number.isFinite(data.values[key]))) {
      throw new Error('Invalid response');
    }
    latest = data;
    requestFailed = false;
    displayed = connection.selectReadings(displayed, data, Date.now() / 1000);
    render(displayed?.values || { grid: null, pv: null, soc: null, battery: null, load: null }, displayed?.charging_routing);
  } catch {
    if (activeRequest === request) requestFailed = true;
  } finally {
    clearTimeout(timeout);
    if (activeRequest === request) {
      activeRequest = null;
      updateStatus();
    }
  }
}
function suspendOverview() {
  suspended = true;
  cancelRequest();
  flowAnimation.setEnabled(false);
}
function showOffline() {
  cancelRequest();
  requestFailed = true;
  updateStatus();
}
function resumeOverview() {
  if (!suspended || document.hidden) return;
  suspended = false;
  updateDate();
  if (navigator.onLine === false) showOffline();
  refresh({ resuming: true });
}
if (demo) {
  scene.classList.add('sample-flow');
  document.querySelector('.demo').lastChild.textContent = ' Demo preview';
  document.querySelector('#scene-status').textContent = 'Sample energy flow';
  const previewChoice = document.createElement('select');
  previewChoice.setAttribute('aria-label', 'Preview scenario');
  ['Grid / waiting', 'Solar / charging', 'Solar + battery', 'Battery only', 'High power / layout check'].forEach((label, index) => {
    const option = document.createElement('option'); option.value = index; option.textContent = label; previewChoice.append(option);
  });
  previewChoice.addEventListener('change', () => { sampleIndex = Number(previewChoice.value); paused = true; pauseButton.textContent = 'Resume demo'; document.body.classList.remove('paused'); render(samples[sampleIndex]); });
  document.querySelector('footer').append(previewChoice);
  render(samples[0]);
  setInterval(() => {
    if (paused) return;
    sampleIndex = (sampleIndex + 1) % samples.length;
    previewChoice.value = sampleIndex;
    render(samples[sampleIndex]);
  }, 5000);
} else {
  render({ grid: null, pv: null, soc: null, battery: null, load: null });
  updateStatus();
  refresh();
  setInterval(refresh, 5000);
  setInterval(updateStatus, 1000);
  document.addEventListener('visibilitychange', () => document.hidden ? suspendOverview() : resumeOverview());
  window.addEventListener('pagehide', suspendOverview);
  window.addEventListener('pageshow', event => { if (event.persisted) resumeOverview(); });
  window.addEventListener('offline', showOffline);
  window.addEventListener('online', () => { refresh(); });
}
window.addEventListener('languagechange', () => {
  updateDate();
  if (displayed) render(displayed.values, displayed.charging_routing);
  else if (demo) render(samples[sampleIndex]);
  // Other Overview modules translate captions synchronously in this same event.
  if (!demo) queueMicrotask(updateStatus);
});
}
