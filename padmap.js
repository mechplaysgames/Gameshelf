// Gameshelf: one way for every page to read a controller.
// Browsers know the button layout of popular controllers ("standard" mapping). For others (mapping "") Chromium
// gives the raw layout from Linux, and Gameshelf's /api/controllers/layouts says which raw button and axis is which
// (worked out from the controller's capabilities). GSPad.read() returns either kind in the standard layout:
//   buttons: 0 A, 1 B, 2 X, 3 Y, 4 LB, 5 RB, 6 LT, 7 RT, 8 Select, 9 Start, 10 L3, 11 R3,
//            12 up, 13 down, 14 left, 15 right, 16 Guide      axes: 0 left X, 1 left Y, 2 right X, 3 right Y
(function () {
  let layouts = {};
  let loading = null;
  function load() {
    if (loading) return loading;
    loading = fetch("/api/controllers/layouts")
      .then((r) => r.json())
      .then((j) => { layouts = j || {}; })
      .catch(() => {})
      .finally(() => { setTimeout(() => (loading = null), 2000); });
    return loading;
  }
  load();
  window.addEventListener("gamepadconnected", (e) => { if (e.gamepad.mapping !== "standard") load(); });

  const ids = (p) => {
    const m = /vendor:\s*([0-9a-f]{4}).*?product:\s*([0-9a-f]{4})/i.exec(p.id) || /^([0-9a-f]{4})-([0-9a-f]{4})-/i.exec(p.id);
    return m ? `${m[1].toLowerCase()}:${m[2].toLowerCase()}` : "";
  };
  const STD = ["a", "b", "x", "y", "lb", "rb", "lt", "rt", "select", "start", "ls", "rs", "up", "down", "left", "right", "guide"];

  function read(p) {
    if (!p) return null;
    if (p.mapping === "standard") {
      return { buttons: p.buttons.map((b) => !!(b && (b.pressed || b.value > 0.5))), axes: [...p.axes], raw: false };
    }
    const L = layouts[ids(p)];
    if (!L) {
      load();
      return null;                     // not known (yet): ignore it rather than guess
    }
    const btn = (n) => {
      const i = L.buttons[n];
      return i !== undefined && !!(p.buttons[i] && (p.buttons[i].pressed || p.buttons[i].value > 0.5));
    };
    const axis = (n) => {
      const i = L.axes[n];
      return i !== undefined ? p.axes[i] || 0 : 0;
    };
    const buttons = STD.map(btn);
    // triggers that are axes (rest at -1, pressed toward +1)
    if (L.buttons.lt === undefined && L.axes.lt !== undefined) buttons[6] = axis("lt") > 0;
    if (L.buttons.rt === undefined && L.axes.rt !== undefined) buttons[7] = axis("rt") > 0;
    // a D-pad that is a hat (two axes of -1 / 0 / 1)
    if (L.buttons.up === undefined && L.axes.haty !== undefined) {
      buttons[12] = axis("haty") < -0.5;
      buttons[13] = axis("haty") > 0.5;
      buttons[14] = axis("hatx") < -0.5;
      buttons[15] = axis("hatx") > 0.5;
    }
    return { buttons, axes: [axis("lx"), axis("ly"), axis("rx"), axis("ry")], raw: true };
  }
  window.GSPad = { read, load, layouts: () => layouts };
})();
