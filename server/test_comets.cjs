// Dependency-free regression checks for the exact production animation engine.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../app.js'), 'utf8').split('// Shared localization')[0];
const context = { window: {} };
vm.runInNewContext(source, context);
const { roundedOutline, borderBranches, cubic, timings, phaseAt, cadence, beamStateAt, BorderPassCoalescer } = context.window.energyComets;
const near=(a,b)=>assert.ok(Math.hypot(a.x-b.x,a.y-b.y)<1e-6);
for(const shape of [{x:10,y:20,width:190,height:160,radius:17},{x:3,y:5,width:128,height:227,radius:14}]) {
  const outline=roundedOutline(shape);
  for(const side of ['top','right','bottom','left']) for(const fraction of [.25,.5,.8]) {
    const port=outline.port(side,fraction);
    const source=borderBranches(outline,port,true),target=borderBranches(outline,port,false);
    near(source[0].point(0),source[1].point(0));
    near(source[0].point(source[0].length),port);
    near(source[1].point(source[1].length),port);
    near(target[0].point(0),port);near(target[1].point(0),port);
    near(target[0].point(target[0].length),target[1].point(target[1].length));
    for(let i=0;i<200;i++) {
      const p=outline.point(i*outline.length/199);
      assert.ok(p.x>=shape.x-1e-8&&p.x<=shape.x+shape.width+1e-8);
      assert.ok(p.y>=shape.y-1e-8&&p.y<=shape.y+shape.height+1e-8);
    }
  }
}
const curve=cubic({x:0,y:0},{x:0,y:100},{x:100,y:100},{x:100,y:0});
near(curve.point(0),{x:0,y:0});near(curve.point(curve.length),{x:100,y:0});
assert.ok(curve.length>190&&curve.length<210);
const timing=timings(320);
assert.equal(timing.travel,320/450);
assert.equal(timings(10).travel,.4);
assert.equal(timings(600).travel,1.2);
assert.equal(timings(2000).travel,1.2);
assert.equal(timing.gather,.8);
assert.equal(timing.spread,.8);
assert.equal(timing.fade,.35);
assert.equal(timing.rest,.45);
for(const length of [0,10,180,320,540,600,2000]) {
  assert.ok(timings(length).travel>=.4&&timings(length).travel<=1.2);
}
assert.equal(phaseAt(0,timing).phase,'gather');
assert.equal(phaseAt(timing.gather+.001,timing).phase,'travel');
assert.equal(phaseAt(timing.gather+timing.travel+.001,timing).phase,'spread');
assert.equal(phaseAt(timing.total+.01,timing).phase,'gather');
for(const [watts,beams] of [[-1,0],[0,0],[NaN,0],[Infinity,0],[1,1],[299.99,1],[300,2],[999.99,2],[1000,2],[1000.01,3],[2000,3]]) {
  const schedule=cadence(watts,timing);
  assert.equal(schedule.beams,beams,`tier at ${watts} W`);
  assert.equal(schedule.interval,beams ? timing.total/beams : 0);
}
// Test exact staggered starts and repeat boundaries at short and long lengths.
for(const length of [10,320,600]) for(const watts of [250,550,1200]) {
  const t=timings(length),schedule=cadence(watts,t),n=schedule.beams;
  for(let index=0;index<n;index++) {
    const launch=index*schedule.interval;
    assert.equal(beamStateAt(launch-.001,t,index,n).phase,'waiting');
    assert.equal(beamStateAt(launch+.001,t,index,n).phase,'gather');
    assert.equal(beamStateAt(launch+t.total-.001,t,index,n).phase,'rest');
    assert.equal(beamStateAt(launch+t.total+.001,t,index,n).phase,'gather');
  }
  for(let step=0;step<1000;step++) {
    const time=step*t.total/200;
    const active=Array.from({length:n},(_,index)=>beamStateAt(time,t,index,n)).filter(state=>!['waiting','rest'].includes(state.phase));
    assert.ok(active.length<=n);
    if(n===1&&time<t.total) assert.notEqual(beamStateAt(time,t,0,n).phase,'waiting');
  }
}
assert.equal(beamStateAt(1,timing,0,0).phase,'waiting');
assert.equal(beamStateAt(timing.total+.1,timing,0,3).cycle,1);
const merged = new BorderPassCoalescer();
const first={id:'solar-house:0:0:source',box:'solar',phase:'gather',progress:.1};
const overlap={id:'solar-battery:0:0:source',box:'solar',phase:'gather',progress:0};
const receiver={id:'solar-house:0:0:target',box:'load',phase:'spread',progress:.2};
assert.equal(merged.select([first]).get('solar').id,first.id);
let selection=merged.select([first,overlap,receiver]);
assert.equal(selection.size,2); // One pair per box, not one pair per request.
assert.equal(selection.get('solar').id,first.id); // No preemption mid-pass.
selection=merged.select([overlap,receiver]);
assert.equal(selection.has('solar'),false); // Absorbed overlap is never replayed.
assert.equal(selection.get('load').id,receiver.id);
assert.equal(merged.select([{...receiver,phase:'fade'}]).get('load').phase,'fade');
assert.equal(merged.select([]).size,0);
assert.equal(merged.seen.size,0);
const next={...first,id:'solar-house:0:1:source'};
assert.equal(merged.select([next,overlap]).get('solar').id,next.id);
merged.reset();
assert.equal(merged.select([overlap]).get('solar').id,overlap.id);
// Exercise shared source/receiver cards across asynchronous, repeated routes.
for(const shared of ['source','target']) {
  merged.reset();
  for(let frame=0;frame<2400;frame++) {
    const requests=[];
    for(const [route,length,delay] of [['a',10,0],['b',400,.7]]) {
      const t=timings(length);
      for(let index=0;index<3;index++) {
        const state=beamStateAt(frame/60-delay,t,index,3);
        if(shared==='source'&&state.phase==='gather'||shared==='target'&&['spread','fade'].includes(state.phase)) {
          requests.push({id:`${route}:${index}:${state.cycle}:${shared}`,box:'shared',...state});
        }
      }
    }
    const chosen=merged.select(requests);
    assert.ok(chosen.size<=1);
    assert.ok(merged.seen.size<=6);
    if(chosen.size) assert.ok(requests.some(request=>request.id===chosen.get('shared').id));
  }
}
console.log('PASS: geometry, 0.8 s borders, 0.4–1.2 s travel, power tiers, staggered cycles and uninterrupted, non-queued shared border passes.');

// Minimal SVG/RAF host tests the real renderer without a DOM package or network.
class Node {
  constructor(rect = {}) {
    this.rect = rect; this.children = []; this.dataset = {}; this.attributes = {};
    this.style = {
      setProperty(name, value) { this[name] = value; },
      removeProperty(name) { delete this[name]; },
    };
  }
  append(...nodes) { nodes.forEach(node => { node.parent = this; this.children.push(node); }); }
  setAttribute(name, value) {
    this.attributes[name] = value;
    if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(value);
  }
  remove() { this.parent.children = this.parent.children.filter(child => child !== this); }
  getBoundingClientRect() { return this.rect; }
}
const scene = new Node({left:0, top:0, width:740, height:500});
const cards = {
  grid: new Node({left:30, top:45, width:190, height:145}),
  solar: new Node({left:520, top:45, width:190, height:210}),
  battery: new Node({left:520, top:280, width:190, height:175}),
  load: new Node({left:30, top:300, width:190, height:140}),
};
scene.querySelector = selector => cards[selector.slice(1).replace('-label', '')];
const events = {}, media = {matches:false, addEventListener(_, fn) {this.change = fn;}, removeEventListener() {this.change = null;}};
let resize, intersection, placementChanged, visibilityDisconnected = false, disconnected = false, sequence = 0, timestamp = 0;
const frames = new Map();
const document = {
  body:new Node(), hidden:false, createElementNS:() => new Node(),
  addEventListener(name, fn) {events[name] = fn;}, removeEventListener(name) {delete events[name];},
};
const windowEvents = {};
let themeColor = '#169779';
const palette = {};
const host = {window:{innerWidth:1280, addEventListener(name, fn) {windowEvents[name] = fn;}, removeEventListener(name) {delete windowEvents[name];}}, document, matchMedia:() => media,
  getComputedStyle:() => ({borderTopLeftRadius:'18px', getPropertyValue:name => palette[name] ?? themeColor}),
  requestAnimationFrame(fn) { const id = ++sequence; frames.set(id, fn); return id; },
  cancelAnimationFrame(id) { frames.delete(id); },
  ResizeObserver: class {constructor(fn) {resize = fn;} observe() {} disconnect() {disconnected = true;}},
  MutationObserver: class {
    constructor(fn) { this.notify = fn; }
    observe(target, options) {
      assert.equal(target, document.body);
      assert.ok(options.attributes && (!options.attributeFilter || options.attributeFilter.includes('class')));
      placementChanged = this.notify;
    }
    disconnect() { placementChanged = undefined; }
  },
  IntersectionObserver: class {constructor(fn) {intersection = fn;} observe() {} disconnect() {visibilityDisconnected = true;}},
};
vm.runInNewContext(source, host);
const engine = host.window.energyComets.create(scene);
const layer = scene.children[0];
function frame() {
  const scheduled = [...frames.values()]; frames.clear(); timestamp += 1000 / 60;
  scheduled.forEach(fn => fn(timestamp));
}
function routes() { return layer.children.filter(node => node.dataset.cometRoute); }
function setFlow(watts) { engine.setState({routes:{solarHouse:true, solarBattery:true}, routeWatts:{solarHouse:watts, solarBattery:watts}}); }
setFlow(550); engine.setEnabled(true); frame();
assert.equal(layer.dataset.motion, 'offscreen');
assert.equal(frames.size, 0, 'No continuous frame before visibility is known');
intersection([{target: scene, isIntersecting: true}]);
assert.equal(routes().length, 2);
assert.ok(routes().every(route => route.dataset.beamLimit === 2));
const originalRoute = routes()[0];
for (let i = 0; i < 30; i++) frame();
setFlow(650); frame();
assert.equal(routes()[0], originalRoute, 'same-tier poll retains SVG and animation progress');
assert.equal(routes()[0].dataset.watts, 650);
for (let i = 0; i < 400; i++) {
  frame();
  assert.ok(frames.size <= 1, 'one pending animation frame');
  assert.ok(routes().every(route => Number(route.dataset.activeBeams) <= 2));
  assert.ok(layer.children.filter(node => node.dataset.borderBox).length <= 3);
}
setFlow(1200); frame();
assert.notEqual(routes()[0], originalRoute, 'tier change rebuilds bounded beam slots');
assert.ok(routes().every(route => route.dataset.beamLimit === 3));
engine.setEnabled(false);
assert.equal(frames.size, 0);
assert.equal(layer.style.display, 'none', 'non-live readings hide all tracks and particles');
assert.ok(routes().every(route => route.dataset.activeBeams === '0'));
engine.setEnabled(true);
assert.equal(layer.dataset.motion, 'running');
intersection([{target: scene, isIntersecting: false}]);
assert.equal(frames.size, 0, 'Scrolling offscreen cancels the animation loop');
assert.equal(layer.dataset.motion, 'offscreen');
intersection([{target: scene, isIntersecting: true}]);
assert.equal(frames.size, 1, 'Returning onscreen resumes exactly one loop');
media.matches = true; media.change();
assert.equal(frames.size, 0);
assert.equal(layer.style.display, '');
assert.equal(layer.dataset.motion, 'reduced');
assert.ok(routes().every(route => route.dataset.activeBeams === '0'));
media.matches = false; media.change();
document.hidden = true; events.visibilitychange();
assert.equal(frames.size, 0);
assert.equal(layer.dataset.motion, 'hidden');
document.hidden = false; events.visibilitychange(); frame();
assert.equal(layer.dataset.motion, 'running');
const beforeResize = routes()[0];
cards.solar.rect.height += 10; resize(); frame();
assert.notEqual(routes()[0], beforeResize);
const beforeTheme = routes()[0];
themeColor = '#5fd4bb'; windowEvents.themechange();
assert.equal(routes()[0], beforeTheme, 'theme change preserves active geometry and cadence');
const trackOf = route => route.children.find(node => node.attributes.class === 'comet-track');
const underlayOf = route => route.children.find(node => node.attributes.class === 'comet-track-underlay');
const arrowOf = route => route.children.find(node => node.attributes.class === 'flow-chevron');
function trackPoints(route) {
  return [...trackOf(route).attributes.d.matchAll(/[ML](-?[\d.]+) (-?[\d.]+)/g)]
    .map(match => ({ x: Number(match[1]), y: Number(match[2]) }));
}
function setColumns(viewport, sceneWidth, margin, cardWidth) {
  host.window.innerWidth = viewport;
  scene.rect.width = sceneWidth;
  for (const [id, card] of Object.entries(cards)) {
    card.rect.width = cardWidth;
    card.rect.left = ['grid','load'].includes(id) ? margin : sceneWidth - margin - cardWidth;
  }
}
assert.equal(trackOf(routes()[0]).attributes.stroke, themeColor);
assert.equal(underlayOf(routes()[0]).attributes.d, trackOf(routes()[0]).attributes.d, 'underlay follows the existing route without changing cadence or geometry');
setColumns(462, 430, 16, 191);
engine.setState({routes:{batteryHouse:true}, routeWatts:{batteryHouse:550}}); frame();
const points = trackPoints(routes()[0]);
assert.ok(points[0].x > points.at(-1).x && arrowOf(routes()[0]), 'short link points from battery to house');
assert.equal(routes()[0].dataset.short, 'true');
assert.ok(!routes()[0].children.some(node => node.attributes.class === 'comet-port'), 'no touching port dots in the narrow gap');
assert.ok(points.length > 2);
assert.ok(points.every(point => Math.abs(point.y - points[0].y) < .02), 'narrow battery link stays level rather than hanging below cards');
assert.ok(points.every(point => point.y >= cards.load.rect.top && point.y <= cards.load.rect.top + cards.load.rect.height));
palette['--theme-grid'] = '#bc98f0';
palette['--theme-solar'] = '#ffbf60';
const chargingWatts = {gridHouse:1850, gridBattery:2510, solarBattery:2970, solarHouse:350};
const chargingRoutes = Object.fromEntries(Object.keys(chargingWatts).map(key => [key, true]));
for (const [viewport, sceneWidth, margin, cardWidth] of [[320,296,8,134], [393,365,12,162], [767,704,24,210], [1280,920,40,210]]) {
  setColumns(viewport, sceneWidth, margin, cardWidth);
  engine.setState({routes:chargingRoutes, routeWatts:chargingWatts}); resize(); frame();
  assert.equal(routes().length, 4);
  const paths = {};
  for (const route of routes()) {
    const key = route.dataset.cometRoute;
    const track = trackOf(route);
    assert.equal(track.attributes.stroke, palette[key.startsWith('grid') ? '--theme-grid' : '--theme-solar']);
    assert.ok(arrowOf(route), `${key} needs a direction marker even with motion disabled`);
    paths[key] = trackPoints(route);
    assert.ok(paths[key].length > 2);
    for (const {rect} of Object.values(cards)) {
      assert.ok(paths[key].every(({x,y}) => x <= rect.left || x >= rect.left + rect.width || y <= rect.top || y >= rect.top + rect.height),
        `${key} passes through a card at ${viewport}px`);
    }
  }
  assert.ok(paths.gridBattery[0].x > paths.gridHouse[0].x, 'split grid feeds use distinct exit ports');
  assert.ok(paths.gridBattery.at(-1).x < paths.solarBattery.at(-1).x, 'charging feeds enter different sides of the battery');
  for (const rail of [paths.gridHouse, paths.solarBattery]) {
    assert.ok(rail.every(p => Math.abs(p.x - rail[0].x) < .02), 'outer feeds stay vertical');
  }
  if (viewport === 1280) {
    const leftEdge = margin + cardWidth, rightEdge = sceneWidth - leftEdge;
    for (const path of [paths.gridBattery, paths.solarHouse]) {
      assert.ok(path.every(p => p.x > leftEdge && p.x < rightEdge), 'wide cross-feed stays between columns');
    }
  }
}
const batteryBorders = layer.children.filter(node => node.dataset.borderBox === 'battery');
assert.deepEqual(batteryBorders.map(node => node.dataset.borderLane).sort(), ['gridBattery','solarBattery']);
let simultaneous = false;
for (let i = 0; i < 480 && !simultaneous; i++) {
  frame();
  simultaneous = batteryBorders.every(node => node.dataset.phase === 'spread');
}
assert.ok(simultaneous, 'both source colours can spread around the battery at the same time');
for (const node of batteryBorders) {
  const expected = palette[node.dataset.borderLane === 'gridBattery' ? '--theme-grid' : '--theme-solar'];
  assert.equal(node.children[0].children[0].attributes.stroke, expected, 'the arrival retains its source colour');
}
// The 462px phone layout leaves only 16px between columns. Both cross-feeds
// must turn in the open space below the taller Solar card, away from the seam.
setColumns(462, 430, 16, 191);
scene.rect.height = 676;
Object.assign(cards.grid.rect, {top:64, height:112});
Object.assign(cards.solar.rect, {top:64, height:177});
Object.assign(cards.load.rect, {top:506, height:108});
Object.assign(cards.battery.rect, {top:441, height:173});
const gridOnly = { routes:{gridHouse:true, gridBattery:true}, routeWatts:{gridHouse:466, gridBattery:2710} };
engine.setState(gridOnly); frame();
const pathFor = key => trackPoints(routes().find(route => route.dataset.cometRoute === key));
function crossingHeight(path, from, to) {
  const start = path[0], end = path.at(-1);
  assert.ok(start.y > from.top + from.height && start.x > from.left && start.x < from.left + from.width,
    'exit through the source bottom');
  assert.ok(end.y < to.top && end.x > to.left && end.x < to.left + to.width,
    'arrive through the destination top');
  const middle = path.filter(p => Math.abs(p.x - scene.rect.width / 2) < 20);
  assert.ok(middle.length > 2 && middle.every(p => Math.abs(p.y - middle[0].y) < .02),
    'the route crosses the seam horizontally');
  assert.ok(middle[0].y > cards.solar.rect.top + cards.solar.rect.height && middle[0].y < cards.battery.rect.top);
  return middle[0].y;
}
const originalGrid = pathFor('gridBattery');
crossingHeight(originalGrid, cards.grid.rect, cards.battery.rect);
const originalArtworkTop = parseFloat(scene.style['--diagram-top']);
// The seasonal class moves both top cards without changing their size.
cards.grid.rect.top += 16;
cards.solar.rect.top += 16;
placementChanged([{target:document.body, type:'attributes', attributeName:'class'}]); frame();
assert.equal(pathFor('gridBattery')[0].y, originalGrid[0].y + 16, 'ports follow position-only changes');
assert.equal(parseFloat(scene.style['--diagram-top']), originalArtworkTop + 16, 'illustration follows the new lanes');
engine.setState({routes:chargingRoutes, routeWatts:chargingWatts}); frame();
const gridLane = crossingHeight(pathFor('gridBattery'), cards.grid.rect, cards.battery.rect);
const solarLane = crossingHeight(pathFor('solarHouse'), cards.solar.rect, cards.load.rect);
assert.ok(Math.abs(gridLane - solarLane) > 6, 'simultaneous charging routes use separate horizontal tracks');

engine.setState({routes:{}, routeWatts:{}}); frame();
assert.equal(routes().length, 0);
assert.equal(frames.size, 0);
assert.equal(layer.dataset.motion, 'idle');
engine.destroy();
assert.equal(scene.style['--diagram-top'], undefined);
assert.equal(scene.style['--diagram-size'], undefined);
assert.equal(scene.children.length, 0);
assert.equal(disconnected, true);
assert.equal(placementChanged, undefined, 'release the body class observer on teardown');
assert.equal(visibilityDisconnected, true);
assert.equal(events.visibilitychange, undefined);
assert.equal(media.change, null);
assert.equal(windowEvents.themechange, undefined);
console.log('PASS: renderer lifecycle, same-tier polling, tier/geometry rebuilds, bounded SVG/RAF, non-live shutdown, hidden tabs, reduced motion, idle and cleanup.');
