"use strict";

const byId = id => document.getElementById(id);
const menu = document.querySelector(".menu-toggle");
const nav = byId("navigation");
const setMenu = open => menu.setAttribute("aria-expanded", String(open));

menu.onclick = () => setMenu(menu.getAttribute("aria-expanded") !== "true");
nav.onclick = () => setMenu(false);
document.addEventListener("click", event => {
  if (!menu.contains(event.target)) setMenu(false);
});
document.addEventListener("focusin", event => {
  if (!nav.contains(event.target) && !menu.contains(event.target)) setMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
    setMenu(false);
    menu.focus();
  }
});
matchMedia("(max-width: 640px)").addEventListener("change", () => setMenu(false));

const panes = [...document.querySelectorAll(".pane")];
const tabs = byId("tabs");
const demo = byId("demo");
const rail = demo.querySelector(".rail");
const blade = document.querySelector(".blade");
const options = byId("options");
const settings = byId("settings");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const tools = [
  ["music", "#FF915C"], ["note", "#FFCF67"], ["timer", "#78CEFF"],
  ["calendar", "#FF8382"], ["system", "#58DFBB"], ["clipboard", "#BAA6FF"], ["folder", "#BADF75"],
];
const wrap = index => (index + panes.length) % panes.length;
const slideWidth = () => rail.clientWidth + 16;
const translate = x => "translateX(" + x + "px)";
let selected = 0;
let openedByHover = false;
let slide;
let drag;

function setOptions(open) {
  settings.setAttribute("aria-expanded", String(open));
  options.hidden = !open;
}
settings.onclick = () => setOptions(options.hidden);
function dismissOptions(event) {
  if (!options.contains(event.target) && !settings.contains(event.target)) setOptions(false);
}
document.addEventListener("pointerdown", dismissOptions);
document.addEventListener("focusin", dismissOptions);

function showPreview(expanded, hover = false) {
  openedByHover = hover;
  setOptions(false);
  drag = null;
  resetRail();
  demo.hidden = !expanded;
  blade.setAttribute("aria-expanded", String(expanded));
  byId("hint").textContent = expanded ? "Swipe or drag sideways to switch tools" :
    (matchMedia("(hover: hover)").matches ? "Hover over the black line to open" : "Tap the black line to open");
  syncPlayback();
}

function openPreview() {
  showPreview(true);
  tabs.children[selected].focus({preventScroll: true});
}

function minimizePreview() {
  showPreview(false);
  blade.focus({preventScroll: true});
}

byId("minimize").onclick = minimizePreview;
blade.onclick = openPreview;
blade.onpointerenter = event => {
  if (event.pointerType === "mouse") showPreview(true, true);
};
document.querySelector(".wallpaper").onpointerleave = () => {
  if (openedByHover && !drag && !demo.contains(document.activeElement)) showPreview(false);
};
demo.onkeydown = event => {
  if (event.key !== "Escape") return;
  if (options.hidden) minimizePreview();
  else {
    setOptions(false);
    settings.focus();
  }
};
nav.querySelector('a[href="#preview"]').onclick = event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  requestAnimationFrame(openPreview);
};

// Keep the real form controls mounted so a swipe preserves notes, seeking and timers.
function resetRail() {
  slide?.cancel();
  slide = null;
  demo.classList.remove("dragging");
  rail.style.transform = "";
  panes.forEach((pane, i) => {
    pane.style.transform = "";
    pane.hidden = pane.inert = i !== selected;
  });
}

function placeNeighbor(index, direction) {
  const pane = panes[index];
  pane.style.transform = translate(direction * slideWidth());
  pane.hidden = false;
}

function selectTab(index, direction = Math.sign(index - selected), offset = 0) {
  const previous = selected;
  const moveFocus = tabs.contains(document.activeElement) || panes[previous].contains(document.activeElement);
  drag = null;
  resetRail();
  selected = index;
  const [icon, accent] = tools[index];
  byId("section").textContent = tabs.children[index].title;
  demo.querySelector(".bar use").setAttribute("href", "#" + icon);
  demo.style.setProperty("--accent", accent);
  [...tabs.children].forEach((tab, i) => {
    tab.setAttribute("aria-selected", String(i === index));
    tab.tabIndex = i === index ? 0 : -1;
  });
  if (moveFocus) tabs.children[index].focus({preventScroll: true});

  if (direction && !reducedMotion.matches && !demo.hidden) {
    // A short or cancelled drag slides back, including at the first/last boundary.
    const returning = index === previous;
    placeNeighbor(returning ? wrap(previous + direction) : index, direction);
    panes[previous].inert = !returning;
    panes[index].inert = false;
    const end = returning ? 0 : -direction * slideWidth();
    slide = rail.animate(
      [{transform: translate(offset)}, {transform: translate(end)}],
      {duration: returning ? 160 : 285, fill: "forwards", easing: "cubic-bezier(.22,.72,.22,1)"}
    );
    slide.onfinish = resetRail;
  } else {
    resetRail();
  }
  syncPlayback();
}

panes.forEach((pane, index) => {
  const tab = document.createElement("button");
  tab.setAttribute("role", "tab");
  tab.setAttribute("aria-controls", pane.id);
  tab.id = "tab" + index;
  pane.setAttribute("aria-labelledby", tab.id);
  pane.style.setProperty("--accent", tools[index][1]);
  if (!pane.querySelector("button, input, textarea")) pane.tabIndex = 0;
  tab.title = pane.getAttribute("aria-label");
  tab.setAttribute("aria-label", tab.title);
  tab.onclick = () => selectTab(index);
  tab.onkeydown = event => {
    const step = {ArrowRight: 1, ArrowLeft: -1}[event.key];
    const next = step ? wrap(index + step) : {Home: 0, End: panes.length - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectTab(next, step);
  };
  tabs.append(tab);
});

// Horizontal trackpad gestures work anywhere. Vertical wheel input stays on the header.
let wheelDelta = 0;
let lastWheel = -Infinity;
let lastSwitch = -Infinity;
demo.addEventListener("wheel", event => {
  if (event.ctrlKey || event.metaKey || drag || !options.hidden) return;
  const horizontal = Math.abs(event.deltaX) > Math.abs(event.deltaY);
  if (!horizontal && !event.shiftKey && !event.target.closest(".bar")) return;
  const delta = horizontal ? event.deltaX : event.deltaY;
  if (!delta) return;
  event.preventDefault();
  if (event.timeStamp - lastWheel > 150 || Math.sign(wheelDelta) !== Math.sign(delta)) wheelDelta = 0;
  lastWheel = event.timeStamp;
  if (lastWheel - lastSwitch < 250) return;
  wheelDelta += event.deltaMode === 0 ? delta : delta * 32;
  if (Math.abs(wheelDelta) < 25) return;
  const direction = Math.sign(wheelDelta);
  selectTab(wrap(selected + direction), direction);
  wheelDelta = 0;
  lastSwitch = lastWheel;
}, {passive: false});

demo.addEventListener("pointerdown", event => {
  if (!event.isPrimary || event.button !== 0 || event.target.closest("input:enabled, #settings, #options")) return;
  // Keep text selection available once the user starts editing a note.
  if (event.target.matches("textarea:focus")) return;
  drag = {id: event.pointerId, x: event.clientX, y: event.clientY, start: event.timeStamp, direction: 0};
});

demo.addEventListener("pointermove", event => {
  if (!drag || event.pointerId !== drag.id) return;
  const dx = event.clientX - drag.x;
  const dy = event.clientY - drag.y;
  if (!drag.direction) {
    if (Math.max(Math.abs(dx), Math.abs(dy)) < 7) return;
    if (Math.abs(dx) <= Math.abs(dy)) {
      drag = null;
      return;
    }
    demo.setPointerCapture(event.pointerId);
  }
  const direction = dx < 0 ? 1 : -1;
  if (direction !== drag.direction) {
    resetRail();
    drag.direction = direction;
    demo.classList.add("dragging");
    if (!reducedMotion.matches) placeNeighbor(wrap(selected + direction), direction);
  }
  drag.offset = Math.max(-slideWidth(), Math.min(slideWidth(), dx));
  if (!reducedMotion.matches) rail.style.transform = translate(drag.offset);
});

function releaseDrag(event) {
  if (!drag || event.pointerId !== drag.id) return;
  const {direction, offset, start} = drag;
  drag = null;
  if (!direction) return;
  const distance = Math.abs(offset);
  const flick = distance > 18 && distance / Math.max(event.timeStamp - start, 1) > 0.45;
  const advance = event.type === "pointerup" && (distance >= slideWidth() * 0.16 || flick);
  selectTab(advance ? wrap(selected + direction) : selected, direction, offset);
}
demo.addEventListener("pointerup", releaseDrag);
demo.addEventListener("pointercancel", releaseDrag);
demo.addEventListener("lostpointercapture", event => {
  // A touched child loses its implicit capture when the panel takes over.
  if (event.target === demo) releaseDrag(event);
});
demo.addEventListener("pointerleave", event => {
  if (drag?.id === event.pointerId && !drag.direction) drag = null;
});

const dateFormat = new Intl.DateTimeFormat("en", {weekday:"long", month:"long", day:"numeric"});
const timeFormat = new Intl.DateTimeFormat("en", {hour:"numeric", minute:"2-digit"});
function updateDesktop() {
  const now = new Date();
  byId("date").textContent = dateFormat.format(now);
  byId("desktop-time").textContent = timeFormat.format(now);
  setTimeout(updateDesktop, 60000 - now.getTime() % 60000);
}
updateDesktop();

const wave = document.querySelector(".wave");
[12,22,32,21,13,25,34,17,27,21,12,17,8].forEach((h,index) => {
  const bar = document.createElement("i");
  bar.style.height = h + "px";
  bar.style.animationDelay = -(index * 0.31) + "s";
  wave.append(bar);
});

const tracks = [["Afterglow","Sora Vale",224],["Blue Hour","Juniper Sea",196],["On the Lake","Eden Lane",258]];
const seek = document.querySelector(".seek input");
let track = -1;
let position = 0;
let playing = false;
const clock = s => Math.floor(s/60) + ":" + String(s%60).padStart(2,"0");

function drawTrack() {
  const idle = track < 0;
  const [title, artist, length] = tracks[track] || ["Nothing playing", "Play a song or video to see controls here.", 0];
  panes[0].classList.toggle("has-track", !idle);
  byId("sample").checked = !idle;
  wave.hidden = idle;
  seek.disabled = idle;
  byId("title").textContent = title;
  byId("artist").textContent = artist;
  byId("elapsed").textContent = clock(position);
  byId("length").textContent = clock(length);
  document.querySelector(".cover").style.filter = idle ? "" : "hue-rotate(" + (track * 70) + "deg)";
  seek.max = length || 1;
  seek.value = position;
  seek.setAttribute("aria-valuetext", clock(position) + " of " + clock(length));
  seek.style.setProperty("--done", (position / seek.max) * 100 + "%");
  wave.classList.toggle("paused",!playing);
  const label = playing ? "Pause preview" : idle ? "Play silent sample" : "Play preview";
  byId("toggle").setAttribute("aria-label", label);
  byId("toggle").title = label;
  byId("toggle").querySelector("use").setAttribute("href",playing ? "#pause" : "#play");
}
const active = id => byId(id).getAttribute("aria-pressed") === "true";
for (const name of ["shuffle","repeat"]) {
  byId(name).onclick = () => byId(name).setAttribute("aria-pressed", String(!active(name)));
}
let playbackTick;
function syncPlayback() {
  clearTimeout(playbackTick);
  if (!playing || document.hidden || demo.hidden || selected !== 0) return;
  playbackTick = setTimeout(() => {
    if (++position >= tracks[track][2]) skip(active("repeat") ? 0 : 1);
    else {
      drawTrack();
      syncPlayback();
    }
  }, 1000);
}

function skip(offset) {
  if (active("shuffle") && offset > 0) offset = 1 + Math.floor(Math.random()*(tracks.length-1));
  if (track < 0) track = offset < 0 ? tracks.length - 1 : 0;
  else track = (track + offset + tracks.length) % tracks.length;
  position = 0;
  drawTrack();
  syncPlayback();
}
byId("previous").onclick = () => skip(-1);
byId("forward").onclick = () => skip(1);
byId("sample").onchange = event => {
  track = event.target.checked ? 0 : -1;
  position = 0;
  playing = false;
  drawTrack();
  syncPlayback();
  setOptions(false);
  selectTab(0);
  tabs.children[0].focus({preventScroll: true});
};
byId("toggle").onclick = () => {
  if (track < 0) track = 0;
  playing = !playing;
  drawTrack();
  syncPlayback();
};
seek.oninput = () => {
  position = Number(seek.value);
  drawTrack();
  syncPlayback();
};
document.addEventListener("visibilitychange", syncPlayback);
drawTrack();
selectTab(0);

const duration = 25 * 60 * 1000;
let remaining = duration;
let deadline = 0;
let timerTick;

function drawTime() {
  clearTimeout(timerTick);
  if (deadline) remaining = Math.max(0, deadline - Date.now());
  if (!remaining) deadline = 0;
  byId("time").textContent = clock(Math.ceil(remaining / 1000)).padStart(5, "0");
  let label = "Start";
  if (deadline) label = "Pause";
  else if (!remaining) label = "Restart";
  else if (remaining < duration) label = "Resume";
  byId("start").textContent = label;
  if (deadline) timerTick = setTimeout(drawTime, remaining % 1000 || 1000);
}

byId("start").onclick = () => {
  if (deadline) {
    remaining = Math.max(0, deadline - Date.now());
    deadline = 0;
  } else {
    deadline = Date.now() + (remaining || duration);
  }
  drawTime();
};
byId("reset").onclick = () => {
  deadline = 0;
  remaining = duration;
  drawTime();
};
document.addEventListener("visibilitychange", drawTime);
