// Small enhancements only. Every page reads fully without this file.
(() => {
  const narrow = window.matchMedia("(max-width: 1100px)");

  // The sheet index starts open so it works without script; fold it on narrow screens.
  const index = document.querySelector(".block details");
  if (index && narrow.matches) index.open = false;

  // Mark the section being read: the last heading above a line 30% down the viewport.
  const links = [...document.querySelectorAll(".block .toc a[href^='#']")];
  const targets = links.map((a) => document.getElementById(a.hash.slice(1)));
  if (links.length && targets.every(Boolean)) {
    let queued = false;
    const spy = () => {
      queued = false;
      let current = -1;
      targets.forEach((t, i) => { if (t.getBoundingClientRect().top < innerHeight * 0.3) current = i; });
      links.forEach((a, i) => a.classList.toggle("active", i === current));
    };
    addEventListener("scroll", () => { if (!queued) { queued = true; requestAnimationFrame(spy); } }, { passive: true });
    spy();
  }

  // Sun elevation dial: the same arithmetic as lighting.py with the default settings.
  const dial = document.querySelector("[data-curve]");
  if (!dial) return;
  const input = dial.querySelector("input");
  const output = dial.querySelector("output");
  const why = dial.querySelector(".why");
  const lamp = dial.querySelector(".lamp");
  const NIGHT = { brightness: 25, kelvin: 2200 };
  const DAY = { brightness: 100, kelvin: 4500 };

  // Python's round() sends halves to the even neighbour; match it exactly.
  const pyRound = (x) => {
    const floor = Math.floor(x);
    const diff = x - floor;
    if (diff > 0.5) return floor + 1;
    if (diff < 0.5) return floor;
    return floor % 2 === 0 ? floor : floor + 1;
  };

  // Approximate display color for a color temperature (Tanner Helland's fit).
  const kelvinColor = (k) => {
    const t = k / 100;
    const clamp = (v) => Math.max(0, Math.min(255, Math.round(v)));
    const r = t <= 66 ? 255 : 329.698727446 * Math.pow(t - 60, -0.1332047592);
    const g = t <= 66 ? 99.4708025861 * Math.log(t) - 161.1195681661 : 288.1221695283 * Math.pow(t - 60, -0.0755148492);
    const b = t >= 66 ? 255 : t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307;
    return [clamp(r), clamp(g), clamp(b)];
  };

  const render = () => {
    const elevation = Number(input.value);
    const fraction = Math.min(1, Math.max(0, (elevation + 6) / 21));
    const brightness = pyRound(NIGHT.brightness + fraction * (DAY.brightness - NIGHT.brightness));
    const kelvin = pyRound(NIGHT.kelvin + fraction * (DAY.kelvin - NIGHT.kelvin));
    const sign = elevation < 0 ? "\u2212" : elevation > 0 ? "+" : "";
    output.textContent = `${sign}${Math.abs(elevation).toFixed(1)}\u00b0: ${brightness}% at ${kelvin}\u00a0K`;
    why.textContent = elevation <= -6 ? "Night values: the sun is 6\u00b0 or more below the horizon."
      : elevation >= 15 ? "Day values: the sun is 15\u00b0 or more above the horizon."
      : `Straight-line blend, ${Math.round(fraction * 100)}% of the way from night to day.`;
    const [r, g, b] = kelvinColor(kelvin);
    lamp.style.background = `rgb(${r}, ${g}, ${b})`;
  };
  input.addEventListener("input", render);
  render();
})();
